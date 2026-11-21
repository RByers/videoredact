"""Minimal ONNX graph surgery without the `onnx` package: a protobuf wire-format reader/writer for the few fields
needed to cut an end2end detector before its built-in NMS (CoreML EP cannot run NonMaxSuppression with an empty
result; PDT Q2). Field numbers from onnx.proto3: ModelProto.graph = 7; GraphProto.node = 1, output = 12,
value_info = 13; NodeProto.input = 1, output = 2, name = 3, op_type = 4; ValueInfoProto.name = 1."""
from __future__ import annotations

from typing import Iterator


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = val = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, i
        shift += 7


def _enc_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def fields(buf: bytes) -> Iterator[tuple[int, int, bytes | int, bytes]]:
    """Yield (field number, wire type, value, raw bytes of the whole field)."""
    i = 0
    while i < len(buf):
        start = i
        key, i = _varint(buf, i)
        fn, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 1:
            v, i = buf[i:i + 8], i + 8
        elif wt == 2:
            ln, i = _varint(buf, i)
            v, i = buf[i:i + ln], i + ln
        elif wt == 5:
            v, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        yield fn, wt, v, buf[start:i]


def _ld(fn: int, payload: bytes) -> bytes:
    return _enc_varint((fn << 3) | 2) + _enc_varint(len(payload)) + payload


def node_info(node: bytes) -> dict:
    d = {"input": [], "output": [], "name": "", "op_type": ""}
    for fn, _, v, _ in fields(node):
        if fn == 1:
            d["input"].append(v.decode())
        elif fn == 2:
            d["output"].append(v.decode())
        elif fn == 3:
            d["name"] = v.decode()
        elif fn == 4:
            d["op_type"] = v.decode()
    return d


def graph_of(model: bytes) -> bytes:
    for fn, _, v, _ in fields(model):
        if fn == 7:
            return v
    raise ValueError("no graph")


def list_nodes(model: bytes) -> list[dict]:
    return [node_info(v) for fn, _, v, _ in fields(graph_of(model)) if fn == 1]


def cut_outputs(model: bytes, new_outputs: list[str]) -> bytes:
    """Return a model whose graph outputs are `new_outputs` (existing tensor names) with every node not needed to
    compute them removed. Output ValueInfos carry the name only (ORT infers type/shape)."""
    graph = graph_of(model)
    nodes = [(v, node_info(v)) for fn, _, v, _ in fields(graph) if fn == 1]
    producer = {o: k for k, (_, d) in enumerate(nodes) for o in d["output"]}
    need, stack = set(), list(new_outputs)
    while stack:
        t = stack.pop()
        k = producer.get(t)
        if k is None or k in need:
            continue
        need.add(k)
        stack.extend(x for x in nodes[k][1]["input"] if x)
    out = bytearray()
    k = 0
    for fn, _, v, raw in fields(graph):
        if fn == 1:
            if k in need:
                out += raw
            k += 1
        elif fn in (12, 13):          # drop old outputs and stale value_info
            continue
        else:
            out += raw
    for name in new_outputs:
        out += _ld(12, _ld(1, name.encode()))
    res = bytearray()
    for fn, _, v, raw in fields(model):
        res += _ld(7, bytes(out)) if fn == 7 else raw
    return bytes(res)
