import os
import random
import tempfile

from minidb.btree import BPlusTree
from minidb.pager import Pager


def _fresh():
    path = tempfile.mktemp(suffix=".db")
    return path, Pager(path)


def test_insert_get_update_delete():
    path, p = _fresh()
    t = BPlusTree(p)
    t.put(1, b"a")
    t.put(2, b"b")
    assert t.get(1) == b"a"
    t.put(1, b"A")            # update in place
    assert t.get(1) == b"A"
    assert t.delete(1) is True
    assert t.get(1) is None
    assert t.delete(999) is False
    p.close(); os.remove(path)


def test_splits_and_ordered_scan():
    path, p = _fresh()
    t = BPlusTree(p)
    keys = list(range(3000))
    random.shuffle(keys)
    for k in keys:
        t.put(k, str(k).encode())
    assert t.height() >= 2, "tree should have split into multiple levels"
    assert [k for k, _ in t.scan()] == list(range(3000))
    p.close(); os.remove(path)


def test_range_scan():
    path, p = _fresh()
    t = BPlusTree(p)
    for k in range(1000):
        t.put(k, b"x")
    assert [k for k, _ in t.scan(250, 260)] == list(range(250, 261))
    assert [k for k, _ in t.scan(start=995)] == [995, 996, 997, 998, 999]
    p.close(); os.remove(path)


def test_persistence_across_reopen():
    path, p = _fresh()
    t = BPlusTree(p)
    for k in range(2000):
        t.put(k, f"v{k}".encode())
    root = t.root
    p.flush(); p.close()

    p2 = Pager(path)
    t2 = BPlusTree(p2, root_pno=root)
    assert t2.get(1500) == b"v1500"
    assert len([k for k, _ in t2.scan()]) == 2000
    p2.close(); os.remove(path)
