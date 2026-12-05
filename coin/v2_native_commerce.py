# SPDX-License-Identifier: Apache-2.0
"""Loopback native service provider and operator-scoped MCP requester."""
import os
import argparse
from contextlib import contextmanager, nullcontext
from http.client import HTTPConnection
from http.server import HTTPServer
import json
from pathlib import Path
import resource
import secrets
import signal
import time
import subprocess
import sys

from coin import two_agent_service_external_access_demo as mcp
from coin import v2_commerce_wallet as w

rc, svc, net = w.rc, w.svc, w.net
require = rc.require
SUMMARY, ANALYSIS = svc.SUMMARY_SERVICE_ID, svc.SERVICE_ID
DISCOVER, OBTAIN, APPROVE = "l28_native_discover", "l28_native_quote", "l28_native_pay"
COLLECT, RECOVER = "l28_native_collect", "l28_native_recover"


def catalog(pin, service, payout=None, tender=None):
    info = dict(network=rc.NETWORK, opening=rc.r.PIN, provider=pin, address=payout if rc.VERIFICATION else rc._derive_address(pin),
                service_id=svc._require_service_id(service), price=w.SERVICE_PRICE,
                max_input_chars=svc.MAX_INPUT_CHARS, required_depth=w.DEPTH)
    if rc.ATOMS:
        info.update(asset_id="L28/atom-1e6", atoms_per_l28=rc.SCALE)
    if tender:
        del info["required_depth"]
        info.update(channel=rc.digest(tender.terms), payment_evidence="jointly_acknowledged")
    return info


def verify_delivery(handoff, pin, delivery, store, tender=None):
    offer, txid = handoff["offer"], handoff["payment_id"]
    req, quote = w.verify_offer(offer, pin)
    net.fields(delivery, "service_result", "receipt")
    svc.verify_service_receipt(delivery["receipt"], request=req, quote=quote,
                               service_result=delivery["service_result"], payment_tx_id=txid, **w.PRICING)
    return tender.confirmed(offer, txid) if tender else w.confirmed(store, offer, txid)


class Provider:
    tender = None
    expiry_bound = False

    def __init__(self, args):
        self.expiry_bound = getattr(args, "expiry_bound", False) or (rc.ATOMS and not getattr(args, "tender", None))
        self.store, self.directory = args.store, args.wallet
        self.payout = getattr(args, "payout", None)
        if rc.VERIFICATION:
            spend = args.spending_directory
            # Operator designates the actual spending directory on this host. The OS must
            # deny traversal to the service UID even when the service process ignores this check.
            info = spend.lstat()
            require(spend.is_absolute() and spend == spend.resolve() and spend.is_dir()
                    and info.st_mode & 0o777 == 0o700 and info.st_uid != os.geteuid()
                    and os.geteuid() != 0 and not os.access(spend, os.X_OK), "os_custody_isolation_required")
        self.payer_owner = getattr(args, "payer_owner", None)
        if rc.PRIVATE_TRIAL:
            require(rc.address(self.payer_owner) and self.payer_owner != self.payout
                    and not getattr(args, "tender", None), "invalid_hybrid_enrollment")
        self.key = w.load_key(self.directory, service_only=rc.VERIFICATION)
        self.pin = svc._public_key_hex(self.key)
        self.service, self.payer = args.service, net.identifier(args.payer)
        if rc.VERIFICATION:
            require(rc.address(self.payout) and self.payout != rc._derive_address(self.pin), "invalid_payout")
        self.tender = getattr(args, "tender", None)
        if self.tender:
            require(self.pin == self.tender.pin and self.payout == self.tender.addresses[1]
                    and self.payer == self.tender.terms["keys"][0]
                    and all(not os.access(p, os.W_OK) for p in self.tender.dirs), "channel_enrollment_mismatch")
        self.catalog = catalog(self.pin, self.service, self.payout, self.tender)
        self.catalog_sig = svc._sign_domain(self.key, w.CATALOG_DOMAIN, self.catalog)

    def run(self, path, obj):
        if path == "/catalog":
            net.fields(obj)
            return dict(catalog=self.catalog, signature=self.catalog_sig)
        if path == "/quote":
            net.fields(obj, "request")
            req = obj["request"]
            body = svc.verify_service_request(req, service_id=self.service, **w.PRICING)
            require(body["payer_public_key"] == self.payer and rc.r.hex_value(body["nonce"], 64),
                    "payer_not_enrolled")
            quote = svc.build_service_quote(self.key, request=req, created_at=svc.quote_time_seconds(), **w.PRICING)
            signature = svc._sign_domain(self.key, w.OFFER_DOMAIN, w.binding(
                self.pin, quote["quote_id"], self.payout, expiry_bound=self.expiry_bound,
                payer_owner=self.payer_owner if rc.PRIVATE_TRIAL else None))
            offer = dict(request=req, quote=quote, native_signature=signature)
            if rc.PRIVATE_TRIAL:
                offer["payer_owner"] = self.payer_owner
            if self.expiry_bound:
                offer["payment_policy"] = rc.EXPIRING_COMMERCE
            if rc.VERIFICATION:
                offer["payout"] = self.payout
            return offer
        require(path in ("/collect", "/recover"), "unknown_endpoint")
        net.fields(obj, "offer", "payment_id")
        req, quote = w.verify_offer(obj["offer"], self.pin)
        require(not self.expiry_bound or obj["offer"].get("payment_policy") == rc.EXPIRING_COMMERCE,
                "expiry_bound_offer_required")
        require(req["payer_public_key"] == self.payer and req["service_id"] == self.service, "wrong_service_or_payer")
        if rc.VERIFICATION:
            require(obj["offer"]["payout"] == self.payout, "payout_mismatch")
        if rc.PRIVATE_TRIAL:
            require(obj["offer"]["payer_owner"] == self.payer_owner, "payer_enrollment_mismatch")
        payment = obj["payment_id"]
        from coin.v2_wallet_backup import lock
        with lock(self.directory) if rc.VERIFICATION else nullcontext():
            if self.tender:
                expected = self.tender.confirmed(obj["offer"], payment)
                observation = exchange(self.tender.port, "/channel/open", obj)
                depth = observation.get("funding_depth") if isinstance(observation, dict) else None
                require(type(depth) is int and depth >= w.FUNDING_DEPTH
                        and observation == dict(expected, funding_depth=depth), "channel_funding_uncertain")
            else:
                w.confirmed(self.store, obj["offer"], payment)
            return self.deliver(path, obj, req, quote, payment)

    def deliver(self, path, obj, req, quote, payment):
        filename = payment + ".delivery"
        if (self.directory / filename).exists():
            delivery = w.read(self.directory, filename)
        else:
            has_result = rc.VERIFICATION and (self.directory / (payment + ".computed")).is_file()
            working = self.directory / (payment + ".working")
            require(path == "/collect" or self.tender is not None or has_result or (rc.VERIFICATION and working.is_file()),
                    "delivery_unavailable")
            # On the candidate, confirmed() checks the selected inclusion time against the signed
            # offer. Restarting after expiry does not erase a timely confirmed payment.
            if not rc.VERIFICATION and "payment_policy" not in obj["offer"]:
                svc.verify_purchase_quote(quote, request=req, expected_quote_id=quote["quote_id"], max_price_l28=w.SERVICE_PRICE, **w.PRICING)
            # Only these deterministic services may resume unpublished computation.
            # The directory lock serializes competing recoveries; publication remains exclusive.
            if has_result:
                saved = w.read(self.directory, payment + ".computed")
                require(saved["quote_id"] == quote["quote_id"] and saved["payment_id"] == payment,
                        "conflicting_persisted_job")
                output, now = saved["output"], saved["created_at"]
            else:
                if rc.VERIFICATION and working.is_file():
                    reservation = w.read(self.directory, working.name)
                    require(reservation == {"quote_id": quote["quote_id"]}, "conflicting_persisted_job")
                else:
                    w.record(self.directory, working.name, {"quote_id": quote["quote_id"]})
                output = svc._perform_paid_service(req["input"]["text"], service_id=self.service, payment_verified=True)
                now = svc.quote_time_seconds()
                if rc.VERIFICATION:
                    w.record(self.directory, payment + ".computed", dict(payment_id=payment,
                             quote_id=quote["quote_id"], output=output, created_at=now))
            result = svc.build_service_result(self.key, request=req, quote=quote, payment_tx_id=payment,
                                              output=output, created_at=now, **w.PRICING)
            receipt = svc.build_service_receipt(self.key, request=req, quote=quote, payment_tx_id=payment,
                                                service_result=result, created_at=now, **w.PRICING)
            delivery = dict(service_result=result, receipt=receipt)
            w.record(self.directory, filename, delivery)
        observation = verify_delivery(obj, self.pin, delivery, self.store, self.tender)
        return dict(delivery=delivery, confirmation=observation)


@contextmanager
def transport_deadline(seconds):
    # Both native CLI roles are single-threaded POSIX processes. An inactivity
    # timeout alone lets an enrolled peer occupy the process with partial reads.
    def expired(*_):
        raise TimeoutError("transport_deadline")
    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class Handler(mcp._PurchaseHandler):
    def _write(self, status, payload):
        self.close_connection = True
        raw = w.wire(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def handle(self):
        if not rc.VERIFICATION and rc.NETWORK != rc.TRIAL_NETWORK:
            return super().handle()
        try:
            with transport_deadline(4):
                super().handle()
        finally:
            time.sleep(0.125)

    def do_POST(self):
        try:
            require(self.headers.get_content_type() == "application/json" and not self.headers.get("Transfer-Encoding"),
                    "invalid_content")
            lengths = self.headers.get_all("Content-Length") or []
            require(len(lengths) == 1 and lengths[0].isascii() and lengths[0].isdecimal(), "invalid_length")
            n = int(lengths[0])
            require(0 < n <= w.MAX_PUBLIC, "invalid_length")
            raw = self.rfile.read(n)
            require(len(raw) == n, "incomplete_request")
            if rc.VERIFICATION or rc.NETWORK == rc.TRIAL_NETWORK:
                signal.setitimer(signal.ITIMER_REAL, 0)
            self.close_connection = True
            result = self.server.provider.run(self.path, w.parse(raw))
        except rc.Rejected as exc:
            self._write(409, {"error": str(exc)})
        except Exception:
            self._write(400, {"error":"invalid_or_uncertain_operation"})
        else:
            self._write(200, result)


def exchange(port, path, obj):
    if rc.VERIFICATION or rc.NETWORK == rc.TRIAL_NETWORK:
        with transport_deadline(10):
            return _exchange(port, path, obj)
    return _exchange(port, path, obj)


def _exchange(port, path, obj):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", path, body=w.wire(obj), headers={"Content-Type":"application/json"})
        response = conn.getresponse()
        data = w.parse(response.read(w.MAX_PUBLIC + 1))
        if response.status != 200:
            code = data.get("error") if isinstance(data, dict) else None
            if code not in ("settlement_uncertain","payment_not_selected","insufficient_confirmations","delivery_unavailable"):
                code = "provider_rejected"
            raise rc.Rejected(code)
        return data
    finally:
        conn.close()


TOOLS = {DISCOVER: {}, OBTAIN: {"text":"string"},
         APPROVE: {"quote_id":"string", "approval_handle":"string","input_sha256":"string",w.PRICE_LIMIT_FIELD:"integer"},
         COLLECT: {"payment_id":"string"}, RECOVER: {"payment_id":"string"}}


class Requester:
    def __init__(self, args):
        self.args = args
        self.tender = getattr(args, "tender", None)
        self.grant = w.grant_at(args.wallet, args.grant)
        self.pending = None

    def wallet(self, command, obj):
        a = self.args
        if command == "pay" and self.tender:
            from coin.v2_wallet_backup import lock
            # Serialize channel grants without recursively locking the wallet journal.
            from coin import v2_atom_custody
            with v2_atom_custody.operation(a.wallet, store=a.store, grant=a.grant), lock(a.store):
                return self.tender.pay(a, self.grant, obj)
        argv = [sys.executable, "-E", "-s", "-B", "-m", "coin.v2_commerce_wallet", command,
                "--wallet", str(a.wallet), "--grant", a.grant]
        if command == "pay":
            argv.extend(["--store", str(a.store), "--peer", str(a.peer)])
        out = subprocess.run(argv, cwd=Path(__file__).resolve().parents[1], input=w.wire(obj), capture_output=True, timeout=12)
        require(out.returncode == 0, "wallet_rejected_or_uncertain")
        return w.parse(out.stdout)

    def call(self, tool, args):
        require(tool in TOOLS, "unknown_tool")
        net.fields(args, *TOOLS[tool])
        grant = self.grant
        pin = grant["provider"]
        if tool == DISCOVER:
            signed = exchange(self.args.port, "/catalog", {})
            info = catalog(pin, grant["service"], grant.get("payout"), self.tender)
            require(rc.encode(signed["catalog"]) == rc.encode(info), "invalid_catalog")
            svc._verify_domain(domain=w.CATALOG_DOMAIN, body=info, public_key_hex=pin, signature_hex=signed["signature"])
            return info
        if tool == OBTAIN:
            require(self.pending is None and not (self.args.wallet / (self.args.grant + ".consumed")).exists(),
                    "grant_unavailable")
            text = svc._validate_service_input(args["text"], grant["service"])
            req = self.wallet("request", {"text":text})
            offer = exchange(self.args.port, "/quote", {"request":req})
            original, quote = w.verify_offer(offer, pin)
            require(not getattr(self.args, "expiry_bound", False) or offer.get("payment_policy") == rc.EXPIRING_COMMERCE,
                    "expiry_bound_offer_required")
            require(w.wire(original) == w.wire(req), "substituted_request")
            if rc.VERIFICATION:
                require(offer["payout"] == grant["payout"], "payout_mismatch")
            w.verify_grant_owner(grant, offer)
            w.terms(grant, original)
            svc.verify_purchase_quote(quote, request=req, max_price_l28=grant["budget"], **w.PRICING)
            handle = secrets.token_hex(16)
            self.pending = (handle, offer)
            return dict(quote_id=quote["quote_id"], input_sha256=grant["input_sha256"], amount=quote["amount"],
                        provider=pin, service_id=quote["service_id"], expires_at=quote["expires_at"], approval_handle=handle,
                        **({k: grant[k] for k in ("asset_id", "fee_reserve_atoms", "max_fee_atoms")} if rc.ATOMS else {}))
        if tool == APPROVE:
            if rc.ATOMS:
                rc.units.checked(args[w.PRICE_LIMIT_FIELD])
            require(self.pending is not None and self.pending[0] == args["approval_handle"], "approval_unavailable")
            offer = self.pending[1]
            require(offer["quote"]["quote_id"] == args["quote_id"] and grant["input_sha256"] == args["input_sha256"],
                    "approval_mismatch")
            svc.verify_purchase_quote(offer["quote"], request=offer["request"], expected_quote_id=args["quote_id"],
                                      max_price_l28=svc.validate_max_price_l28(args[w.PRICE_LIMIT_FIELD]), **w.PRICING)
            self.pending = None
            return self.wallet("pay", dict(offer=offer, quote_id=args["quote_id"], input_sha256=args["input_sha256"],
                                           **{w.PRICE_LIMIT_FIELD:args[w.PRICE_LIMIT_FIELD]}))
        handoff = w.read(self.args.wallet, self.args.grant + ".handoff")
        require(handoff["payment_id"] == args["payment_id"], "payment_id_mismatch")
        req, _ = w.verify_offer(handoff["offer"], pin)
        w.verify_grant_owner(grant, handoff["offer"])
        w.terms(grant, req)
        if self.tender:
            self.tender.confirmed(handoff["offer"], handoff["payment_id"])
            w.require_open_funding(*w.snapshot(self.args.store), self.tender.terms)
        else:
            w.confirmed(self.args.store, handoff["offer"], handoff["payment_id"])
        received = exchange(self.args.port, "/recover" if tool == RECOVER else "/collect", handoff)
        check = verify_delivery(handoff, pin, received["delivery"], self.args.store, self.tender)
        if self.tender:
            w.require_open_funding(*w.snapshot(self.args.store), self.tender.terms)
            name = self.args.grant + ".verified"
            if not (self.args.wallet / name).exists():
                from coin import v2_atom_custody
                with v2_atom_custody.operation(self.args.wallet, store=self.args.store):
                    w.record(self.args.wallet, name, received["delivery"])
            require(w.wire(w.read(self.args.wallet, name)) == w.wire(received["delivery"]), "conflicting_delivery")
        return dict(delivery=received["delivery"], confirmation=check)

    def message(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or msg.get("method") not in ("tools/list","tools/call"):
            if isinstance(msg, dict) and msg.get("method") == "initialize":
                self.pending = None
            return mcp.handle_mcp_message(msg)
        id_ = msg.get("id")
        if id_ is None:
            return mcp._mcp_error(None, -32600, "id_required")
        if msg["method"] == "tools/list":
            return mcp._mcp_result(id_, {"tools":[{"name":name, "inputSchema":{"type":"object",
                "properties":{field:{"type":kind} for field,kind in schema.items()}, "required":list(schema),
                "additionalProperties":False}} for name,schema in TOOLS.items()]})
        try:
            params = msg["params"]
            result = self.call(params["name"], params["arguments"])
            err = False
        except Exception as exc:
            result = {"error":str(exc) if isinstance(exc, (rc.Rejected,svc.DemoError)) else "invalid_or_uncertain_operation"}
            err = True
        return mcp._mcp_result(id_, dict(structuredContent=result, isError=err,
                                         content=[{"type":"text","text":w.wire(result).decode()}]))


def main():
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="role", required=True)
    for name in ("provider","mcp","channel-receiver"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--store", required=True, type=Path)
        cmd.add_argument("--wallet", required=True, type=Path)
        cmd.add_argument("--port", required=True, type=int, help="loopback HTTP provider port")
        cmd.add_argument("--channel-config", type=Path, required=name == "channel-receiver")
        if name in ("mcp", "provider"):
            cmd.add_argument("--expiry-bound", action="store_true", help="require the offline direct-payment expiry candidate")
        if name == "provider":
            cmd.add_argument("--payout", required=rc.VERIFICATION)
            cmd.add_argument("--spending-directory", type=Path, required=rc.VERIFICATION)
            cmd.add_argument("--payer", required=True)
            if rc.PRIVATE_TRIAL:
                cmd.add_argument("--payer-owner", required=True, help="enrolled hybrid spending address")
            cmd.add_argument("--service", required=True, choices=svc.SERVICE_IDS)
        elif name == "mcp":
            cmd.add_argument("--grant", required=True)
            cmd.add_argument("--peer", type=int)
    args = p.parse_args()
    if rc.PRIVATE_TRIAL:
        require(not args.channel_config, "direct_commerce_enrollment_required")
    if getattr(args, "expiry_bound", False):
        require((rc.ATOMS or rc.SELECTOR == "offline") and not args.channel_config, "offline_direct_commerce_required")
    if rc.VERIFICATION or rc.NETWORK == rc.TRIAL_NETWORK:
        rc.bootstrap()  # Reject incorrect adoption before accessing even a disposable wallet.
    from coin.v2_channel_commerce import Tender, Receiver
    args.tender = Tender(args.channel_config) if args.channel_config else None
    require((0 if args.role == "provider" else 1) <= args.port <= 65535,"invalid_port")
    if args.role == "mcp":
        if not args.tender:
            net.port(args.peer)
        else:
            require(args.peer is None, "conflicting_payment_routes")
        return mcp.run_mcp_stdio_runtime(native_session=Requester(args))
    provider = Receiver(args) if args.role == "channel-receiver" else Provider(args)
    with HTTPServer(("127.0.0.1",args.port), Handler) as server:
        server.provider = provider
        print(json.dumps(dict(port=server.server_port, public_key=provider.pin)), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
