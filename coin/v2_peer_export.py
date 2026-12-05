# SPDX-License-Identifier: Apache-2.0
"""Read-only loopback endpoint for one enrolled operator's restricted SSH forward."""
import argparse
from contextlib import closing
import socket
import time

from coin import v2_peer_network as net


def export_port(principal):
    return 49400 + net.port(principal) - net.PORTS.start


def public_query(body, principal):
    net.require(type(body) is dict, "invalid_query")
    action = body.get("action")
    if action == "inventory":
        net.fields(body, "action", "from_port", "offset", "epoch")
        net.require(net.port(body["from_port"]) == principal, "foreign_principal")
    elif action == "get":
        net.fields(body, "action", "kind", "id")
        net.require(body["kind"] in ("block", "transaction"), "unknown_kind")
        net.identifier(body["id"])
    else:
        raise net.rc.Rejected("read_only_peer_export")
    return action, {k: v for k, v in body.items() if k != "action"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", type=int, required=True)
    parser.add_argument("--for-peer", type=int, required=True)
    args = parser.parse_args()
    node, principal = net.port(args.node), net.port(args.for_peer)
    net.require(node != principal, "self_peer")
    net.require(net.rc.PRIVATE_TRIAL or net.rc.NETWORK == net.rc.TRIAL_NETWORK, "trial_adoption_required")
    root = net.rc.bootstrap()[0]["id"]
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((net.wire.HOST, export_port(principal)))
        server.listen(4)
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    action, params = public_query(net.read_message(conn, root), principal)
                    result = net.request(node, root, action, **params)
                    net.write_message(conn, root, {"result": result})
                except (OSError, *net.PUBLIC_ERRORS):
                    pass
            # One bounded frame per connection and at most 16 queries/s per enrollment.
            time.sleep(1 / 16)


if __name__ == "__main__":
    main()
