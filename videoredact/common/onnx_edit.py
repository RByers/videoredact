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


def _replace(buf: bytes, fn_target: int, fn_new) -> bytes:
    """Re-encode `buf` with the first length-delimited field `fn_target` replaced by fn_new(old payload)."""
    out, done = bytearray(), False
    for fn, wt, v, raw in fields(buf):
        if fn == fn_target and wt == 2 and not done:
            out += _ld(fn, fn_new(v))
            done = True
        else:
            out += raw
    if not done:
        raise ValueError(f"field {fn_target} not found")
    return bytes(out)


def fix_input_dims(model: bytes, dims: dict[int, int]) -> bytes:
    """Return a model whose first graph input has the given dimensions fixed ({axis: size}), e.g. {2: 640, 3: 640}.
    A fully static input lets the CoreML EP take the whole graph (dynamic H/W makes it reject Resize/Reshape and
    split the graph into CoreML and CPU partitions). Path: ModelProto.graph(7) > GraphProto.input(11) >
    ValueInfoProto.type(2) > TypeProto.tensor_type(1) > Tensor.shape(2) > TensorShapeProto.dim(1);
    Dimension.dim_value = 1 (varint)."""
    def shape(buf: bytes) -> bytes:
        ds = [raw for fn, _, _, raw in fields(buf) if fn == 1]
        for axis, size in dims.items():
            ds[axis] = _ld(1, _enc_varint(1 << 3) + _enc_varint(size))
        return b"".join(ds)
    return _replace(model, 7, lambda g: _replace(g, 11, lambda vi: _replace(
        vi, 2, lambda t: _replace(t, 1, lambda tt: _replace(tt, 2, shape)))))


def split(model: bytes, last_head_node: int) -> tuple[bytes, bytes, list[str]]:
    """Split a graph after node index `last_head_node` -> (head, tail, cross tensor names).
    head: the graph inputs -> the cross tensors (the non-Constant tensors of nodes <= last_head_node that later
    nodes read). tail: the cross tensors (float graph inputs, shape left to ORT) -> the original outputs. Run
    tail.run(None, dict(zip(cross, head.run(cross, feeds)))). Used to put a static conv backbone on CoreML and
    keep a dynamic post-processing tail (TopK/NMS/gathers) on the CPU."""
    graph = graph_of(model)
    nodes = [(raw, node_info(v)) for fn, _, v, raw in fields(graph) if fn == 1]
    producer = {o: k for k, (_, d) in enumerate(nodes) for o in d["output"]}
    cross: list[str] = []
    for k, (_, d) in enumerate(nodes):
        if k <= last_head_node:
            continue
        for t in d["input"]:
            p = producer.get(t)
            if p is not None and p <= last_head_node and nodes[p][1]["op_type"] != "Constant" and t not in cross:
                cross.append(t)
    if not cross:
        raise ValueError("split point has no cross tensors")
    head = cut_outputs(model, cross)
    in_head, stack = set(), list(cross)
    while stack:
        k = producer.get(stack.pop())
        if k is None or k in in_head:
            continue
        in_head.add(k)
        stack.extend(x for x in nodes[k][1]["input"] if x)
    out = bytearray()
    k = 0
    for fn, _, v, raw in fields(graph):
        if fn == 1:
            if not (k in in_head and k <= last_head_node and nodes[k][1]["op_type"] != "Constant"):
                out += raw
            k += 1
        elif fn in (11, 13):          # new inputs below; stale value_info dropped
            continue
        else:
            out += raw
    float_tensor = _ld(1, _enc_varint(1 << 3) + _enc_varint(1))      # TypeProto.tensor_type{elem_type=FLOAT}
    for t in cross:
        out += _ld(11, _ld(1, t.encode()) + _ld(2, float_tensor))
    tail = bytearray()
    for fn, _, v, raw in fields(model):
        tail += _ld(7, bytes(out)) if fn == 7 else raw
    return head, bytes(tail), cross


def set_int_attr(model: bytes, op_type: str, attr: str, value: int) -> tuple[bytes, int]:
    """Return (model with every `op_type` node's INT attribute `attr` set to `value`, number of nodes changed).
    Used to clear SCRFD's AveragePool ceil_mode=1 (the ResNet-D shortcut, k=2 s=2): the CoreML EP's NeuralNetwork
    format rejects ceil_mode=1, and on the static 640 input every pooled map has even H/W, where ceil and floor
    give the same output. Path: NodeProto.attribute(5) > AttributeProto{name=1, i=3 (varint)}."""
    count = 0

    def node(buf: bytes) -> bytes:
        nonlocal count
        if node_info(buf)["op_type"] != op_type:
            return buf
        out = bytearray()
        for fn, wt, v, raw in fields(buf):
            if fn == 5 and wt == 2 and any(f == 1 and x == attr.encode() for f, _, x, _ in fields(v)):
                a = bytearray()
                for f2, _, _, r2 in fields(v):
                    a += (_enc_varint(3 << 3) + _enc_varint(value)) if f2 == 3 else r2
                out += _ld(5, bytes(a))
                count += 1
            else:
                out += raw
        return bytes(out)

    def graph(g: bytes) -> bytes:
        return b"".join(_ld(1, node(v)) if fn == 1 and wt == 2 else raw for fn, wt, v, raw in fields(g))

    return _replace(model, 7, graph), count
