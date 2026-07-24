"""
A disk-backed B+tree.

Why a B+tree and not a hash index? Two reasons interviewers care about:

  1. **Range scans.** All records live in the *leaves*, and the leaves are chained
     left-to-right, so `WHERE id BETWEEN 10 AND 900` is one descent plus a linear
     walk. A hash index would have to probe every key.
  2. **Shallow, wide nodes.** Each node is one page, so a node holds many keys and
     the tree stays ~3-4 levels deep even for millions of rows — meaning ~3-4 disk
     reads to find any row.

Node layout (one page):
    [ flags:1 | count:2 | next_leaf:4 ]  then entries.
  - leaf entry:     key:8 | vlen:4 | value bytes
  - internal entry: key:8 | child:4     (plus a trailing rightmost child pointer)

Keys are signed 64-bit ints; values are arbitrary bytes (a serialized row).
"""
from __future__ import annotations

import struct
from typing import Iterator, Optional, Tuple

from .pager import PAGE_SIZE, Pager

LEAF = 1
INTERNAL = 0
HDR = struct.calcsize("<BHI")  # flags, count, next_leaf


class _Node:
    def __init__(self, pno: int, is_leaf: bool):
        self.pno = pno
        self.is_leaf = is_leaf
        self.next_leaf = 0
        self.keys: list[int] = []
        self.values: list[bytes] = []   # leaf only
        self.children: list[int] = []   # internal only (len == len(keys) + 1)

    # ---------- serialisation ----------
    def serialize(self) -> bytes:
        buf = bytearray(PAGE_SIZE)
        struct.pack_into("<BHI", buf, 0, LEAF if self.is_leaf else INTERNAL,
                         len(self.keys), self.next_leaf)
        off = HDR
        if self.is_leaf:
            for k, v in zip(self.keys, self.values):
                struct.pack_into("<qI", buf, off, k, len(v))
                off += 12
                buf[off:off + len(v)] = v
                off += len(v)
        else:
            for k in self.keys:
                struct.pack_into("<q", buf, off, k)
                off += 8
            for c in self.children:
                struct.pack_into("<I", buf, off, c)
                off += 4
        if off > PAGE_SIZE:
            raise OverflowError("node does not fit in a page")
        return bytes(buf)

    @staticmethod
    def deserialize(pno: int, raw: bytes) -> "_Node":
        flags, count, next_leaf = struct.unpack_from("<BHI", raw, 0)
        node = _Node(pno, flags == LEAF)
        node.next_leaf = next_leaf
        off = HDR
        if node.is_leaf:
            for _ in range(count):
                k, vlen = struct.unpack_from("<qI", raw, off)
                off += 12
                node.keys.append(k)
                node.values.append(bytes(raw[off:off + vlen]))
                off += vlen
        else:
            for _ in range(count):
                (k,) = struct.unpack_from("<q", raw, off)
                off += 8
                node.keys.append(k)
            for _ in range(count + 1):
                (c,) = struct.unpack_from("<I", raw, off)
                off += 4
                node.children.append(c)
        return node

    def byte_size(self) -> int:
        if self.is_leaf:
            return HDR + sum(12 + len(v) for v in self.values)
        return HDR + 8 * len(self.keys) + 4 * len(self.children)


class BPlusTree:
    """A B+tree mapping int keys -> bytes values, persisted through a Pager."""

    def __init__(self, pager: Pager, root_pno: Optional[int] = None):
        self.pager = pager
        if root_pno:
            self.root = root_pno
        else:
            self.root = self.pager.allocate_page()
            self._store(_Node(self.root, is_leaf=True))

    # ---------- node io ----------
    def _load(self, pno: int) -> _Node:
        return _Node.deserialize(pno, self.pager.read_page(pno))

    def _store(self, node: _Node):
        self.pager.write_page(node.pno, node.serialize())

    # ---------- search ----------
    def _find_leaf(self, key: int) -> Tuple[_Node, list[_Node]]:
        """Descend to the leaf that should hold `key`, recording the path."""
        node = self._load(self.root)
        path: list[_Node] = []
        while not node.is_leaf:
            path.append(node)
            i = 0
            while i < len(node.keys) and key >= node.keys[i]:
                i += 1
            node = self._load(node.children[i])
        return node, path

    def get(self, key: int) -> Optional[bytes]:
        leaf, _ = self._find_leaf(key)
        for k, v in zip(leaf.keys, leaf.values):
            if k == key:
                return v
        return None

    def scan(self, start: Optional[int] = None, end: Optional[int] = None
             ) -> Iterator[Tuple[int, bytes]]:
        """Ordered range scan — the reason this is a B+tree."""
        node = self._load(self.root)
        while not node.is_leaf:
            if start is None:
                node = self._load(node.children[0])
            else:
                i = 0
                while i < len(node.keys) and start >= node.keys[i]:
                    i += 1
                node = self._load(node.children[i])
        while True:
            for k, v in zip(node.keys, node.values):
                if start is not None and k < start:
                    continue
                if end is not None and k > end:
                    return
                yield k, v
            if not node.next_leaf:
                return
            node = self._load(node.next_leaf)

    # ---------- mutation ----------
    def put(self, key: int, value: bytes):
        leaf, path = self._find_leaf(key)
        # replace existing key
        for i, k in enumerate(leaf.keys):
            if k == key:
                leaf.values[i] = value
                if leaf.byte_size() <= PAGE_SIZE:
                    self._store(leaf)
                    return
                break
        else:
            i = 0
            while i < len(leaf.keys) and leaf.keys[i] < key:
                i += 1
            leaf.keys.insert(i, key)
            leaf.values.insert(i, value)

        if leaf.byte_size() <= PAGE_SIZE:
            self._store(leaf)
        else:
            self._split_leaf(leaf, path)

    def delete(self, key: int) -> bool:
        """Remove a key. (Nodes are not merged — deletions leave slack, which is
        exactly what real engines do until a VACUUM/compaction pass.)"""
        leaf, _ = self._find_leaf(key)
        for i, k in enumerate(leaf.keys):
            if k == key:
                leaf.keys.pop(i)
                leaf.values.pop(i)
                self._store(leaf)
                return True
        return False

    # ---------- splits ----------
    def _split_leaf(self, leaf: _Node, path: list[_Node]):
        mid = len(leaf.keys) // 2
        right = _Node(self.pager.allocate_page(), is_leaf=True)
        right.keys = leaf.keys[mid:]
        right.values = leaf.values[mid:]
        leaf.keys = leaf.keys[:mid]
        leaf.values = leaf.values[:mid]
        right.next_leaf = leaf.next_leaf
        leaf.next_leaf = right.pno
        self._store(leaf)
        self._store(right)
        self._insert_into_parent(leaf, right.keys[0], right, path)

    def _split_internal(self, node: _Node, path: list[_Node]):
        mid = len(node.keys) // 2
        up_key = node.keys[mid]
        right = _Node(self.pager.allocate_page(), is_leaf=False)
        right.keys = node.keys[mid + 1:]
        right.children = node.children[mid + 1:]
        node.keys = node.keys[:mid]
        node.children = node.children[:mid + 1]
        self._store(node)
        self._store(right)
        self._insert_into_parent(node, up_key, right, path)

    def _insert_into_parent(self, left: _Node, key: int, right: _Node,
                            path: list[_Node]):
        if not path:  # we split the root -> grow the tree one level
            new_root = _Node(self.pager.allocate_page(), is_leaf=False)
            new_root.keys = [key]
            new_root.children = [left.pno, right.pno]
            self._store(new_root)
            self.root = new_root.pno
            return
        parent = path.pop()
        i = 0
        while i < len(parent.keys) and parent.keys[i] < key:
            i += 1
        parent.keys.insert(i, key)
        parent.children.insert(i + 1, right.pno)
        if parent.byte_size() <= PAGE_SIZE:
            self._store(parent)
        else:
            self._split_internal(parent, path)

    # ---------- introspection (used by tests & the README benchmark) ----------
    def height(self) -> int:
        node = self._load(self.root)
        h = 1
        while not node.is_leaf:
            node = self._load(node.children[0])
            h += 1
        return h
