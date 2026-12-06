"""WeChat AES-128-ECB, chunked path: a buffer spanning several chunks (and a shorter last one) gives, block by block,
what each block gives alone (the single-block path checked against FIPS-197 / SP 800-38A in the other tests)."""
from __future__ import annotations

import os

from maxxing.messaging.channels import wechat


def test_chunks_match_single_blocks():
    key = os.urandom(16)
    data = os.urandom(2 * wechat.CHUNK + 48)
    enc = wechat.aes_ecb(data, key)
    blocks = range(0, len(data), 16)
    picks = [0, 16, wechat.CHUNK - 16, wechat.CHUNK, 2 * wechat.CHUNK, len(data) - 16]
    for off in picks:
        assert enc[off:off + 16] == wechat.aes_ecb(data[off:off + 16], key)
    assert wechat.aes_ecb(enc, key, decrypt=True) == data and len(enc) == len(blocks) * 16
    assert wechat.decrypt(wechat.encrypt(data[:-3], key), key) == data[:-3]
