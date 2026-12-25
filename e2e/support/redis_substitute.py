"""A stand-in for Redis Stack on computers that cannot run it, such as Windows.

TEST ONLY. Redis Stack has no Windows build, so this serves fakeredis over TCP
and adds the few RediSearch commands that baskr sends: FT._LIST, FT.CREATE,
FT.INFO, FT.DROPINDEX, and a KNN FT.SEARCH with an optional tag filter. Anything
else answers with an error, so an unsupported command fails loudly. It checks
that the client and server work together, not that RediSearch does: CI on Linux
runs the same tests against the real thing.
"""
from __future__ import annotations

import re
import threading

import numpy as np
from fakeredis import TcpFakeServer
from fakeredis._clients._tcp_server import TCPFakeRequestHandler, encode_reply

_QUERY = re.compile(
    rb"(?P<filter>\*|\(?@(?P<tag>\w+):\{(?P<value>(?:\\.|[^}\\])+)\}\)?)"
    rb"=>\[KNN (?P<k>\d+|\$\w+) @(?P<field>\w+) \$(?P<param>\w+) AS (?P<alias>\w+)\]")


class SearchError(Exception):
    pass


class Indexes:
    """Index definitions. The entries are plain hashes in the fake server."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.definitions: dict[bytes, dict] = {}

    def run(self, args: list[bytes], call):
        command = args[0].upper()
        with self.lock:
            if command == b"FT._LIST":
                return list(self.definitions)
            name = args[1]
            if command == b"FT.CREATE":
                return self._create(name, args[2:])
            if name not in self.definitions:
                raise SearchError(f"{name.decode()}: no such index")
            if command == b"FT.INFO":
                index = self.definitions[name]
                return [b"index_name", name, b"attributes", index["attributes"],
                        b"num_docs", len(self._keys(index, call))]
            if command == b"FT.DROPINDEX":
                index = self.definitions.pop(name)
                if [arg.upper() for arg in args[2:]] == [b"DD"]:
                    for key in self._keys(index, call):
                        call(b"DEL", key)
                return b"OK"
            if command == b"FT.SEARCH":
                return self._search(self.definitions[name], args[2:], call)
        raise SearchError(f"unsupported by the test substitute: {command.decode()}")

    def _create(self, name: bytes, args: list[bytes]):
        if name in self.definitions:
            raise SearchError("Index already exists")
        upper = [arg.upper() for arg in args]
        at = upper.index(b"PREFIX")
        count = int(args[at + 1])
        fields = args[upper.index(b"SCHEMA") + 1:]
        dims = int(fields[[f.upper() for f in fields].index(b"DIM") + 1])
        attributes = [[b"identifier", fields[i - 1], b"attribute", fields[i - 1], b"type", kind.upper()]
                      for i, kind in enumerate(fields) if kind.upper() in (b"TAG", b"TEXT", b"VECTOR")]
        self.definitions[name] = {"prefixes": args[at + 2:at + 2 + count], "attributes": attributes, "dims": dims}
        return b"OK"

    @staticmethod
    def _keys(index: dict, call) -> list[bytes]:
        return [key for key in call(b"KEYS", b"*") if key.startswith(tuple(index["prefixes"]))]

    def _search(self, index: dict, args: list[bytes], call):
        match = _QUERY.fullmatch(args[0])
        if not match:
            raise SearchError(f"unsupported query in the test substitute: {args[0]!r}")
        upper = [arg.upper() for arg in args]
        at = upper.index(b"PARAMS")
        flat = args[at + 2:at + 2 + int(args[at + 1])]
        params = dict(zip(flat[::2], flat[1::2]))
        at = upper.index(b"RETURN")
        wanted = args[at + 2:at + 2 + int(args[at + 1])]
        k = match["k"]
        limit = int(params[k[1:]] if k.startswith(b"$") else k)
        if b"LIMIT" in upper:
            at = upper.index(b"LIMIT")
            offset, size = int(args[at + 1]), int(args[at + 2])
        else:
            offset, size = 0, 10
        query = np.frombuffer(params[match["param"]], dtype="float32")
        if len(query) != index["dims"]:
            raise SearchError("Error parsing vector similarity query: query vector blob size does not match")
        wanted_tag = re.sub(rb"\\(.)", rb"\1", match["value"]) if match["tag"] else None

        found = []
        for key in self._keys(index, call):
            flat = call(b"HGETALL", key)
            row = dict(zip(flat[::2], flat[1::2])) if isinstance(flat, list) else flat
            vector = np.frombuffer(row.get(match["field"], b""), dtype="float32")
            if len(vector) != index["dims"] or (wanted_tag is not None and row.get(match["tag"]) != wanted_tag):
                continue
            similarity = float(query @ vector / (np.linalg.norm(query) * np.linalg.norm(vector)))
            row[match["alias"]] = repr(1 - similarity).encode()
            found.append((1 - similarity, key, row))
        found = sorted(found, key=lambda item: item[:2])[:limit]
        reply: list = [len(found)]
        for _, key, row in found[offset:offset + size]:
            reply += [key, [part for name in wanted if name in row for part in (name, row[name])]]
        return reply


class Handler(TCPFakeRequestHandler):
    """Reads whole RESP commands, so that FT.* can be answered here."""

    def setup(self) -> None:
        super().setup()
        self.connection.setblocking(True)

    def _read(self) -> tuple[list[bytes], bytes] | None:
        head = self.rfile.readline()
        if not head:
            return None
        if not head.startswith(b"*"):
            raise ValueError("inline commands are not supported")
        raw, args = [head], []
        for _ in range(int(head[1:])):
            size = self.rfile.readline()
            body = self.rfile.read(int(size[1:]) + 2)
            raw += [size, body]
            args.append(body[:-2])
        return args, b"".join(raw)

    def _call(self, *args: bytes):
        client = self.server.internal()
        try:
            client.send_command(*args)
            return client.read_response()
        finally:
            client.disconnect()

    def handle(self) -> None:
        while True:
            try:
                command = self._read()
                if command is None:
                    return
                args, raw = command
                if args[0].upper().startswith(b"FT."):
                    try:
                        reply = self.server.indexes.run(args, self._call)
                    except (SearchError, ValueError, KeyError) as exc:
                        message = str(exc).replace("\r", " ").replace("\n", " ")
                        self.writer.write(f"-ERR {message}\r\n".encode())
                        self.wfile.flush()
                        continue
                    self.writer.write(encode_reply(reply, 2, nested=True))
                    self.wfile.flush()
                    continue
                self.current_client.get_socket().sendall(raw)
                try:
                    reply = self.current_client.read_response()
                except Exception as exc:  # noqa: BLE001 - sent to the client, as a server would
                    reply = exc
                self.writer.dump(reply)
            except (ConnectionError, OSError):
                return


class SubstituteServer(TcpFakeServer):
    def __init__(self, port: int = 0) -> None:
        super().__init__(("127.0.0.1", port))
        self.RequestHandlerClass = Handler
        self.daemon_threads = True
        self.indexes = Indexes()

    def internal(self):
        from fakeredis._clients._sync import FakeRedisConnection
        return FakeRedisConnection(server=self.fake_server, protocol=2)


def start() -> tuple[SubstituteServer, str]:
    server = SubstituteServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"redis://127.0.0.1:{server.server_address[1]}"
