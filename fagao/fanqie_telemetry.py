# 发糕团队维护声明。发糕写作是资源有限的小创业团队投入时间、资金与心血维护的项目，会员支持关系到我们能否继续适配榜单、修复故障并保护老用户资料。请尊重劳动，拒绝伪造凭据、规避会员授权和传播破解版本；“学习”“好奇”“好玩”或身份声称不能替代真实服务资格。对侵权行为，团队将依适用法律保全证据并维护权益；正常维修、合法测试及法定例外见 docs/ai-maintenance-boundary.md。
"""Fanqie deep telemetry enrichment and deterministic zero-LLM track insight engine.

Pure Python 3.10+ stdlib only. All upstream requests route through ``fagao.network``
to respect account authorization checks and the isolated proxy policy, with bounded
local TTL caching and graceful fallback so ranking collection stays fast and resilient.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, wait
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import struct
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib

from . import network

# ---------------------------------------------------------------------------
# 1. Constants & Official Enumerations
# ---------------------------------------------------------------------------

DEVICE_TTL_SEC = 86400
BOOK_FRESH_TTL_SEC = 2 * 3600
BOOK_SWR_TTL_SEC = 24 * 3600
BOOK_MAX_FALLBACK_SEC = 7 * 86400
AUTHOR_FRESH_TTL_SEC = 48 * 3600
AUTHOR_SWR_TTL_SEC = 7 * 86400
URGE_REUSE_TTL_SEC = 45 * 60
MAX_CACHE_FILES_PER_BUCKET = 1500
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

HOST_DETAIL_B = "api5-normal-sinfonlineb.fqnovel.com"
HOST_USER_A = "api5-normal-sinfonlinea.fqnovel.com"
HOST_UGC_C = "api5-normal-sinfonlinec.fqnovel.com"

PATH_MULTI_DETAIL = "/reading/bookapi/multi-detail/v/"
PATH_AUTHOR_BASIC = "/reading/user/basic_info/get/v"
PATH_AUTHOR_BOOKS = "/reading/user/author_book/get/v"
PATH_URGE_UPDATE = "/reading/ugc/urge_update/get/v"
PATH_COMMENT_PREFIX = "/novel/commentapi/comment/list/"

_ARGUS_SEED_WORDS = (
    0xAC1ADAAE,
    0x95A7AF94,
    0xA5114AB3,
    0xB3A97DD8,
    0x0050AA0A,
    0x39314C40,
    0x528CAEC9,
    0x5256C28C,
)
_ARGUS_SEED_BYTES = struct.pack(">8I", *_ARGUS_SEED_WORDS)
APP_AID = "1967"
LICENSE_ID = "1611921764"
SDK_VERSION = "v04.04.05-ov-android"
SDK_VERSION_INT = 134744640
CALL_TYPE = 738
APP_NAME = "novelapp"
APP_CHANNEL = "googleplay"
APP_VERSION_CODE = "68132"
APP_VERSION_NAME = "6.8.1.32"

_LOW_RAND = b"\xf2\x81"
_HIGH_RAND = b"\x61\x6f"
_XOR_PREFIX = b"\xf2\xf7\xfc\xff\xf2\xf7\xfc\xff"
_ARGUS_HEADER = b"\xa6\x6e\xad\x9f\x77\x01\xd0\x0c\x18"
_MASK32 = 0xFFFFFFFF
_MASK64 = 0xFFFFFFFFFFFFFFFF
_RATIO_CAP = 5.0

_ENCODE_WHITELIST = frozenset({
    "query",
    "client_ab_info",
    "search_source_id",
    "search_id",
    "device_type",
    "resolution",
})

COLD_START_GROUP_ENUM: dict[str, str] = {
    "11": "当前主流",
    "40": "新冷启动机制",
    "10": "存量老书",
    "13": "小众批次",
    "1": "引进·网文",
    "2": "引进·网文",
    "20": "引进·出版",
    "21": "引进·出版",
    "22": "引进·出版",
    "24": "引进·出版",
}
MAINSTREAM_COLD_START_CODES = frozenset({"11", "40"})
LEGACY_COLD_START_CODES = frozenset({"10"})
IMPORTED_COLD_START_CODES = frozenset({"1", "2", "20", "21", "22", "24"})

COLD_START_AUDIT_ENUM: dict[str, str] = {
    "3": "已通过/已放量",
    "2": "静默或未放量",
    "1": "待审核",
}

RISK_LEVEL_ENUM: dict[str, str] = {
    "2": "常态",
    "-1": "低风险/免检",
    "1": "低风险",
    "4": "特例",
    "5": "中风险(限流)",
    "6": "高风险(不予分发)",
}

QUALITY_RATE_ENUM: dict[str, str] = {
    "60": "正常",
    "30": "低质",
    "20": "降权观察",
}

ARCHETYPE_LABELS: dict[str, str] = {
    "S": "潜力黑马",
    "S+T": "黑马·高听书",
    "T": "听书长尾",
    "A": "主流加速",
    "W": "老书/大神盘",
    "W-Matrix": "多书老手",
    "R": "风控预警",
}

TELEMETRY_METRIC_KEYS = (
    "score",
    "urge_count",
    "click_count",
    "shelf_count",
    "read_count_14d",
    "read_count_30d",
    "shelf_count_14d",
    "comment_count",
    "listen_count_14d",
    "listen_count_30d",
    "author_level",
    "author_book_count",
    "cold_start_group",
    "risk_level",
    "cold_start_audit",
)


# ---------------------------------------------------------------------------
# 2. Pure-Arithmetic Request Signing (SM3, Simon, Speck, AES-128-CBC)
# ---------------------------------------------------------------------------


def _pkcs7_pad(data: bytes, block_size: int = 16) -> bytes:
    pad_len = block_size - (len(data) % block_size)
    return data + bytes([pad_len]) * pad_len


def _rotl32(val: int, shift: int) -> int:
    v = val & _MASK32
    s = shift & 31
    if s == 0:
        return v
    return ((v << s) | (v >> (32 - s))) & _MASK32


def _sm3_p0(val: int) -> int:
    v = val & _MASK32
    return (v ^ _rotl32(v, 9) ^ _rotl32(v, 17)) & _MASK32


def _sm3_p1(val: int) -> int:
    v = val & _MASK32
    return (v ^ _rotl32(v, 15) ^ _rotl32(v, 23)) & _MASK32


def sm3_digest(data: bytes) -> bytes:
    msg_len = len(data)
    pad_zero_len = (56 - ((msg_len + 1) % 64)) % 64
    padded = data + b"\x80" + (b"\x00" * pad_zero_len) + struct.pack(">Q", msg_len * 8)

    v0, v1, v2, v3, v4, v5, v6, v7 = (
        0x7380166F,
        0x4914B2B9,
        0x172442D7,
        0xDA8A0600,
        0xA96F30BC,
        0x163138AA,
        0xE38DEE4D,
        0xB0FB0E4E,
    )
    w = [0] * 68
    w1 = [0] * 64

    for off in range(0, len(padded), 64):
        w[:16] = struct.unpack_from(">16I", padded, off)
        for j in range(16, 68):
            x = w[j - 16] ^ w[j - 9] ^ _rotl32(w[j - 3], 15)
            w[j] = (_sm3_p1(x) ^ _rotl32(w[j - 13], 7) ^ w[j - 6]) & _MASK32
        for j in range(64):
            w1[j] = w[j] ^ w[j + 4]

        a, b, c, d, e, f, g, h = v0, v1, v2, v3, v4, v5, v6, v7
        for j in range(64):
            tj = 0x79CC4519 if j <= 15 else 0x7A879D8A
            a_r12 = _rotl32(a, 12)
            ss1 = _rotl32((a_r12 + e + _rotl32(tj, j)) & _MASK32, 7)
            ss2 = ss1 ^ a_r12
            if j <= 15:
                ff_val = a ^ b ^ c
                gg_val = e ^ f ^ g
            else:
                ff_val = (a & b) | (a & c) | (b & c)
                gg_val = (e & f) | ((~e & _MASK32) & g)
            tt1 = (ff_val + d + ss2 + w1[j]) & _MASK32
            tt2 = (gg_val + h + ss1 + w[j]) & _MASK32
            d = c
            c = _rotl32(b, 9)
            b = a
            a = tt1
            h = g
            g = _rotl32(f, 19)
            f = e
            e = _sm3_p0(tt2)

        v0 ^= a
        v1 ^= b
        v2 ^= c
        v3 ^= d
        v4 ^= e
        v5 ^= f
        v6 ^= g
        v7 ^= h

    return struct.pack(">8I", v0, v1, v2, v3, v4, v5, v6, v7)


def _rotr64(v: int, n: int) -> int:
    return ((v << (64 - n)) | (v >> n)) & _MASK64


def _simon_expand_key(key4: tuple[int, int, int, int]) -> tuple[int, ...]:
    z4 = 0x3DC94C3A046D678B
    rk = [key4[0] & _MASK64, key4[1] & _MASK64, key4[2] & _MASK64, key4[3] & _MASK64]
    for i in range(4, 72):
        tmp = _rotr64(rk[i - 1], 3) ^ rk[i - 3]
        tmp ^= _rotr64(tmp, 1)
        z_bit = (z4 >> ((i - 4) % 62)) & 1
        rk.append(((~rk[i - 4]) ^ tmp ^ z_bit ^ 3) & _MASK64)
    return tuple(rk)


def _simon_encrypt_block(x: int, y: int, rk: tuple[int, ...]) -> tuple[int, int]:
    for k in rk:
        rl1 = ((y << 1) | (y >> 63)) & _MASK64
        rl8 = ((y << 8) | (y >> 56)) & _MASK64
        rl2 = ((y << 2) | (y >> 62)) & _MASK64
        x, y = y, (x ^ (rl1 & rl8) ^ rl2 ^ k) & _MASK64
    return (x, y)


def _speck_encrypt(key32: bytes, plaintext: bytes) -> bytes:
    padded = _pkcs7_pad(plaintext, 16)
    k0, l0, l1, l2 = struct.unpack("<4Q", key32)
    ks = [k0]
    ls = [l0, l1, l2]
    for idx in range(33):
        lx = ls[idx]
        kx = ks[idx]
        rs_x = ((lx << 56) | (lx >> 8)) & _MASK64
        new_x = idx ^ ((rs_x + kx) & _MASK64)
        ls_y = ((kx >> 61) | (kx << 3)) & _MASK64
        ls.append(new_x)
        ks.append(new_x ^ ls_y)

    out = bytearray(len(padded))
    for off in range(0, len(padded), 16):
        y, x = struct.unpack_from("<2Q", padded, off)
        for rk in ks:
            rs_x = ((x << 56) | (x >> 8)) & _MASK64
            x = rk ^ ((rs_x + y) & _MASK64)
            ls_y = ((y >> 61) | (y << 3)) & _MASK64
            y = x ^ ls_y
        struct.pack_into("<2Q", out, off, y, x)
    return bytes(out)


def _build_aes_tables() -> tuple[tuple[int, ...], tuple[int, ...]]:
    exp_tbl = [0] * 512
    log_tbl = [0] * 256
    x = 1
    for i in range(255):
        exp_tbl[i] = x
        exp_tbl[i + 255] = x
        log_tbl[x] = i
        x2 = (x << 1) ^ (0x11B if (x & 0x80) else 0)
        x = x2 ^ x
    sbox = [0] * 256
    for v in range(256):
        inv = 0 if v == 0 else exp_tbl[255 - log_tbl[v]]
        s = inv
        for sh in (1, 2, 3, 4):
            s ^= ((inv << sh) | (inv >> (8 - sh))) & 0xFF
        sbox[v] = (s ^ 0x63) & 0xFF
    xtime = [((i << 1) ^ (0x11B if (i & 0x80) else 0)) & 0xFF for i in range(256)]
    return (tuple(sbox), tuple(xtime))


_AES_SBOX, _AES_XTIME = _build_aes_tables()
_AES_RCON = (0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _aes128_expand_key(key16: bytes) -> tuple[bytes, ...]:
    w = [list(key16[i : i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = list(w[i - 1])
        if i % 4 == 0:
            temp = [
                _AES_SBOX[temp[1]] ^ _AES_RCON[i // 4],
                _AES_SBOX[temp[2]],
                _AES_SBOX[temp[3]],
                _AES_SBOX[temp[0]],
            ]
        prev = w[i - 4]
        w.append([prev[j] ^ temp[j] for j in range(4)])
    return tuple(bytes(b for word in w[r * 4 : (r + 1) * 4] for b in word) for r in range(11))


def _aes128_encrypt_block(block16: bytes, round_keys: tuple[bytes, ...]) -> bytes:
    sb = _AES_SBOX
    xt = _AES_XTIME
    rk0 = round_keys[0]
    s = [block16[i] ^ rk0[i] for i in range(16)]
    for r in range(1, 10):
        rk = round_keys[r]
        t0, t4, t8, t12 = sb[s[0]], sb[s[4]], sb[s[8]], sb[s[12]]
        t1, t5, t9, t13 = sb[s[5]], sb[s[9]], sb[s[13]], sb[s[1]]
        t2, t6, t10, t14 = sb[s[10]], sb[s[14]], sb[s[2]], sb[s[6]]
        t3, t7, t11, t15 = sb[s[15]], sb[s[3]], sb[s[7]], sb[s[11]]
        u0 = t0 ^ t1 ^ t2 ^ t3
        u1 = t4 ^ t5 ^ t6 ^ t7
        u2 = t8 ^ t9 ^ t10 ^ t11
        u3 = t12 ^ t13 ^ t14 ^ t15
        s = [
            t0 ^ u0 ^ xt[t0 ^ t1] ^ rk[0],
            t1 ^ u0 ^ xt[t1 ^ t2] ^ rk[1],
            t2 ^ u0 ^ xt[t2 ^ t3] ^ rk[2],
            t3 ^ u0 ^ xt[t3 ^ t0] ^ rk[3],
            t4 ^ u1 ^ xt[t4 ^ t5] ^ rk[4],
            t5 ^ u1 ^ xt[t5 ^ t6] ^ rk[5],
            t6 ^ u1 ^ xt[t6 ^ t7] ^ rk[6],
            t7 ^ u1 ^ xt[t7 ^ t4] ^ rk[7],
            t8 ^ u2 ^ xt[t8 ^ t9] ^ rk[8],
            t9 ^ u2 ^ xt[t9 ^ t10] ^ rk[9],
            t10 ^ u2 ^ xt[t10 ^ t11] ^ rk[10],
            t11 ^ u2 ^ xt[t11 ^ t8] ^ rk[11],
            t12 ^ u3 ^ xt[t12 ^ t13] ^ rk[12],
            t13 ^ u3 ^ xt[t13 ^ t14] ^ rk[13],
            t14 ^ u3 ^ xt[t14 ^ t15] ^ rk[14],
            t15 ^ u3 ^ xt[t15 ^ t12] ^ rk[15],
        ]
    rk10 = round_keys[10]
    return bytes([
        sb[s[0]] ^ rk10[0], sb[s[5]] ^ rk10[1], sb[s[10]] ^ rk10[2], sb[s[15]] ^ rk10[3],
        sb[s[4]] ^ rk10[4], sb[s[9]] ^ rk10[5], sb[s[14]] ^ rk10[6], sb[s[3]] ^ rk10[7],
        sb[s[8]] ^ rk10[8], sb[s[13]] ^ rk10[9], sb[s[2]] ^ rk10[10], sb[s[7]] ^ rk10[11],
        sb[s[12]] ^ rk10[12], sb[s[1]] ^ rk10[13], sb[s[6]] ^ rk10[14], sb[s[11]] ^ rk10[15],
    ])


def _aes128_cbc_encrypt(plaintext: bytes, round_keys: tuple[bytes, ...], iv16: bytes) -> bytes:
    padded = _pkcs7_pad(plaintext, 16)
    out = bytearray(len(padded))
    prev = iv16
    for off in range(0, len(padded), 16):
        xored = bytes(padded[off + j] ^ prev[j] for j in range(16))
        prev = _aes128_encrypt_block(xored, round_keys)
        out[off : off + 16] = prev
    return bytes(out)


_SM3_SEED_DIGEST = sm3_digest(_ARGUS_SEED_BYTES + _LOW_RAND + _HIGH_RAND + _ARGUS_SEED_BYTES)
_SIMON_RK = _simon_expand_key(struct.unpack("<4Q", _SM3_SEED_DIGEST))
_ARGUS_AES_RK = _aes128_expand_key(hashlib.md5(_ARGUS_SEED_BYTES[:16]).digest())
_ARGUS_AES_IV = hashlib.md5(_ARGUS_SEED_BYTES[16:]).digest()


class _ProtobufWriter:
    def __init__(self) -> None:
        self._buf = bytearray()

    def _write_varint(self, val: int) -> _ProtobufWriter:
        v = int(val) & _MASK32
        while v >= 0x80:
            self._buf.append((v & 0x7F) | 0x80)
            v >>= 7
        self._buf.append(v & 0x7F)
        return self

    def varint(self, field_num: int, val: int) -> _ProtobufWriter:
        self._write_varint((field_num << 3) | 0)
        return self._write_varint(val)

    def bytes_field(self, field_num: int, raw: bytes) -> _ProtobufWriter:
        self._write_varint((field_num << 3) | 2)
        self._write_varint(len(raw))
        self._buf.extend(raw)
        return self

    def string(self, field_num: int, text: str) -> _ProtobufWriter:
        return self.bytes_field(field_num, text.encode("utf-8"))

    def to_bytes(self) -> bytes:
        return bytes(self._buf)


_ARGUS_SUB15 = _ProtobufWriter().varint(1, 1).varint(2, 1).varint(3, 1).varint(7, 3348294860).to_bytes()
_ARGUS_SUB23 = _ProtobufWriter().string(1, "NX551J").varint(2, 8196).varint(4, 2162219008).to_bytes()
_ZERO16_SM3_6 = sm3_digest(b"\x00" * 16)[:6]


def get_ladon(timestamp: int) -> str:
    rand4 = os.urandom(4)
    plaintext = f"{timestamp}-{LICENSE_ID}-{APP_AID}".encode("utf-8")
    md5_hex_key = hashlib.md5(rand4 + APP_AID.encode("utf-8")).hexdigest().encode("ascii")
    encrypted = _speck_encrypt(md5_hex_key, plaintext)
    return base64.b64encode(rand4 + encrypted).decode("ascii")


def get_argus(raw_query: str, xss_stub: str, timestamp: int) -> str:
    device_id = ""
    version_name = ""
    for part in raw_query.split("&"):
        if part.startswith("device_id="):
            device_id = urllib.parse.unquote_plus(part[10:])
        elif part.startswith("version_name="):
            version_name = urllib.parse.unquote_plus(part[13:])

    body_hash = (
        sm3_digest(bytes.fromhex(xss_stub[:32]))[:6]
        if (xss_stub and len(xss_stub) >= 32)
        else _ZERO16_SM3_6
    )
    query_hash = _ZERO16_SM3_6 if not raw_query else sm3_digest(raw_query.encode("utf-8"))[:6]
    rand_u31 = struct.unpack("<I", os.urandom(4))[0] % 0x7FFFFFFF

    pb = (
        _ProtobufWriter()
        .varint(1, 0x20200929 * 2)
        .varint(2, 2)
        .varint(3, rand_u31)
        .string(4, APP_AID)
        .string(5, device_id)
        .string(6, LICENSE_ID)
        .string(7, version_name)
        .string(8, SDK_VERSION)
        .varint(9, SDK_VERSION_INT)
        .bytes_field(10, b"\x00" * 8)
        .varint(11, 0)
        .varint(12, timestamp * 2)
        .bytes_field(13, body_hash)
        .bytes_field(14, query_hash)
        .bytes_field(15, _ARGUS_SUB15)
        .string(16, "")
        .string(20, "none")
        .varint(21, CALL_TYPE)
        .bytes_field(23, _ARGUS_SUB23)
        .varint(25, 2)
        .to_bytes()
    )
    pb_padded = _pkcs7_pad(pb, 16)
    enc = bytearray(len(pb_padded))
    for off in range(0, len(pb_padded), 16):
        x0, y0 = struct.unpack_from("<2Q", pb_padded, off)
        x1, y1 = _simon_encrypt_block(x0, y0, _SIMON_RK)
        struct.pack_into("<2Q", enc, off, x1, y1)

    data = bytearray(_XOR_PREFIX + enc)
    for idx in range(8, len(data)):
        data[idx] ^= data[idx & 7]
    data.reverse()

    pt = _ARGUS_HEADER + bytes(data) + _HIGH_RAND
    ct = _aes128_cbc_encrypt(pt, _ARGUS_AES_RK, _ARGUS_AES_IV)
    return base64.b64encode(_LOW_RAND + ct).decode("ascii")


def sign_request(raw_query: str, body: bytes | None = None, timestamp: int | None = None) -> dict[str, str]:
    now_ms = int(time.time() * 1000) if timestamp is None else int(timestamp) * 1000
    ts_sec = now_ms // 1000
    has_body = bool(body and len(body) > 0)
    xss_stub = hashlib.md5(body).hexdigest() if has_body and body is not None else ""
    headers = {
        "x-argus": get_argus(raw_query, xss_stub, ts_sec),
        "x-ladon": get_ladon(ts_sec),
        "x-khronos": str(ts_sec),
        "x-ss-req-ticket": str(now_ms),
    }
    if has_body:
        headers["X-SS-STUB"] = xss_stub
    return headers


# ---------------------------------------------------------------------------
# 3. Bounded Local TTL Cache & Authorized HTTP Transport
# ---------------------------------------------------------------------------

_DEVICE_MODELS: dict[str, tuple[str, ...]] = {
    "Xiaomi": ("24031PN0DC", "2304FPN6DC", "22081212C", "M2102K1AC"),
    "HUAWEI": ("ELS-AN00", "TAS-AL00", "ANA-AN00", "LIO-AN00"),
    "OPPO": ("CPH2371", "CPH2499", "PGBM10", "PJE110"),
    "vivo": ("V2197A", "V2308", "V2324", "V2403"),
    "OnePlus": ("LE2100", "PHB110", "PJA110", "CPH2449"),
}
_ANDROID_SPECS: tuple[tuple[str, int], ...] = (("12", 32), ("13", 33), ("14", 34), ("11", 30))
_SCREEN_SPECS: tuple[tuple[str, int], ...] = (("2400*1080", 480), ("2340*1080", 440), ("3200*1440", 640))
_CPU_ABIS: tuple[str, ...] = ("arm64-v8a", "armeabi-v7a")

_device_lock = threading.Lock()
_active_device: dict[str, Any] | None = None
_prune_counter = 0


def _cache_root(data_dir: Path | str | None) -> Path | None:
    if data_dir is None:
        return None
    try:
        return Path(data_dir).expanduser().resolve() / "cache" / "fanqie_telemetry"
    except (OSError, TypeError, ValueError):
        return None


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    global _prune_counter
    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp_name = tempfile.mkstemp(prefix=".fq-tel-", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp_name, target)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            return
        _prune_counter += 1
        if _prune_counter % 64 == 0:
            _prune_cache_bucket(target.parent)
    except OSError:
        pass


def _prune_cache_bucket(folder: Path, max_files: int = MAX_CACHE_FILES_PER_BUCKET) -> None:
    """Bound cache size on disk so long-term daily scanning never bloats user storage."""
    try:
        entries = [p for p in folder.iterdir() if p.is_file() and p.suffix == ".json" and not p.name.startswith(".")]
        if len(entries) <= max_files:
            return
        entries.sort(key=lambda p: p.stat().st_mtime)
        for stale in entries[: len(entries) - max_files]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass


def _read_json_with_age(target: Path | None) -> tuple[dict[str, Any] | None, float]:
    if target is None or not target.is_file():
        return (None, 1e12)
    try:
        stat = target.stat()
        if stat.st_size > 512 * 1024:
            return (None, 1e12)
        age = max(0.0, time.time() - stat.st_mtime)
        obj = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            return (obj, age)
    except (OSError, ValueError, TypeError):
        pass
    return (None, 1e12)


def _rand_numeric_id(length: int = 15) -> str:
    rng = random.SystemRandom()
    return str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(length - 1))


def generate_virtual_device() -> dict[str, Any]:
    rng = random.SystemRandom()
    brand = rng.choice(tuple(_DEVICE_MODELS.keys()))
    dtype = rng.choice(_DEVICE_MODELS[brand])
    os_ver, os_api = rng.choice(_ANDROID_SPECS)
    res, dpi = rng.choice(_SCREEN_SPECS)
    rel = f"V{rng.randint(1000, 9999)}{rng.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ')}"
    device_id = _rand_numeric_id(15)
    install_id = _rand_numeric_id(15)
    ua = (
        f"com.dragon.read.oversea.gp/{APP_VERSION_CODE} "
        f"(Linux; U; Android {os_ver}; zh_CN; {dtype}; Build/{rel};)"
    )
    return {
        "deviceBrand": brand,
        "deviceType": dtype,
        "deviceId": device_id,
        "installId": install_id,
        "cdid": str(uuid.uuid4()),
        "resolution": res,
        "dpi": str(dpi),
        "hostAbi": rng.choice(_CPU_ABIS),
        "romVersion": f"{rel}+release-keys",
        "osVersion": os_ver,
        "osApi": os_api,
        "aid": APP_AID,
        "versionCode": APP_VERSION_CODE,
        "versionName": APP_VERSION_NAME,
        "updateVersionCode": APP_VERSION_CODE,
        "userAgent": ua,
        "cookie": f"store-region=cn-zj; store-region-src=did; install_id={install_id};",
        "createdAt": int(time.time()),
    }


def get_device_session(data_dir: Path | str | None = None, force_rotate: bool = False) -> dict[str, Any]:
    global _active_device
    root = _cache_root(data_dir)
    session_file = (root / "device_session.json") if root is not None else None
    with _device_lock:
        if not force_rotate and _active_device is not None:
            if time.time() - float(_active_device.get("createdAt") or 0) < DEVICE_TTL_SEC:
                return _active_device
        if not force_rotate and session_file is not None:
            cached, age = _read_json_with_age(session_file)
            if cached and age < DEVICE_TTL_SEC and cached.get("deviceId") and cached.get("installId"):
                _active_device = cached
                return cached
        fresh = generate_virtual_device()
        _active_device = fresh
        if session_file is not None:
            _atomic_write_json(session_file, fresh)
        return fresh


def _encode_param_val(key: str, val: Any) -> str:
    txt = "" if val is None else str(val)
    if key in _ENCODE_WHITELIST:
        if "%" in txt:
            return txt
        return urllib.parse.quote(txt, safe="").replace("%20", "+")
    return txt


def _build_query_string(device: dict[str, Any], extra: dict[str, Any] | None = None) -> str:
    now_ms = str(int(time.time() * 1000))
    params: dict[str, Any] = {
        "iid": device["installId"],
        "device_id": device["deviceId"],
        "ac": "wifi",
        "channel": APP_CHANNEL,
        "aid": device["aid"],
        "app_name": APP_NAME,
        "version_code": device["versionCode"],
        "version_name": device["versionName"],
        "device_platform": "android",
        "os": "android",
        "ssmix": "a",
        "device_type": device["deviceType"],
        "device_brand": device["deviceBrand"],
        "language": "zh",
        "os_api": str(device["osApi"]),
        "os_version": device["osVersion"],
        "manifest_version_code": device["versionCode"],
        "resolution": device["resolution"],
        "dpi": device["dpi"],
        "update_version_code": device["updateVersionCode"],
        "_rticket": now_ms,
        "host_abi": device["hostAbi"],
        "dragon_device_type": "phone",
        "pv_player": device["versionCode"],
        "compliance_status": "0",
        "need_personal_recommend": "1",
        "player_so_load": "1",
        "is_android_pad_screen": "0",
        "rom_version": device["romVersion"],
        "cdid": device["cdid"],
    }
    if extra:
        params.update(extra)
    return "&".join(f"{k}={_encode_param_val(k, v)}" for k, v in params.items())


def _build_common_headers(device: dict[str, Any]) -> dict[str, str]:
    now_ms = int(time.time() * 1000)
    rand_tail = random.randint(1, 1999999999)
    return {
        "Cookie": device["cookie"],
        "User-Agent": device["userAgent"],
        "Accept": "application/json; charset=utf-8",
        "Accept-Encoding": "gzip",
        "x-xs-from-web": "0",
        "x-ss-req-ticket": str(now_ms),
        "x-reading-request": f"{now_ms}-{rand_tail}",
        "x-vc-bdturing-sdk-version": "3.7.2.cn",
        "lc": "101",
        "sdk-version": "2",
        "passport-sdk-version": "50564",
        "x-tt-store-region": "cn-zj",
        "x-tt-store-region-src": "did",
    }


def _authorized_http_json(
    url: str,
    headers: dict[str, str],
    body: bytes | None = None,
    timeout: float = 3.5,
) -> dict[str, Any]:
    """Execute one HTTP(S) call through fagao.network, respecting membership & proxy policy."""
    network.check_authorization()
    method = "POST" if body is not None else "GET"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    with network.build_opener().open(request, timeout=timeout) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("telemetry response exceeded size cap")
        enc = str(response.headers.get("Content-Encoding") or "").lower()
        if raw and ("gzip" in enc or raw[:2] == b"\x1f\x8b"):
            raw = zlib.decompress(raw, 16 + zlib.MAX_WBITS)
    if not raw:
        return {}
    parsed = json.loads(raw.decode("utf-8", errors="replace"))
    return parsed if isinstance(parsed, dict) else {}


def _signed_api_json(
    host: str,
    path: str,
    extra_params: dict[str, Any] | None = None,
    post_obj: dict[str, Any] | None = None,
    timeout: float = 3.5,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    network.check_authorization()
    body_bytes: bytes | None = None
    if post_obj is not None:
        body_bytes = json.dumps(post_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    for attempt in range(2):
        dev = get_device_session(data_dir=data_dir, force_rotate=(attempt > 0))
        raw_query = _build_query_string(dev, extra_params)
        headers = _build_common_headers(dev)
        headers.update(sign_request(raw_query, body_bytes))
        if body_bytes is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        url = f"https://{host}{path}?{raw_query}"
        try:
            result = _authorized_http_json(url, headers=headers, body=body_bytes, timeout=timeout)
            if result or attempt > 0:
                return result
        except Exception as exc:
            if network.is_authorization_error(exc):
                raise
            if attempt > 0:
                raise
    return {}


def _fetch_multi_detail_chunk(
    chunk_ids: list[str],
    timeout: float = 3.5,
    data_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    if not chunk_ids:
        return []
    obj = _signed_api_json(
        host=HOST_DETAIL_B,
        path=PATH_MULTI_DETAIL,
        extra_params={"book_id": ",".join(chunk_ids)},
        timeout=timeout,
        data_dir=data_dir,
    )
    data = obj.get("data")
    if obj.get("code") == 0 and isinstance(data, list):
        return [it for it in data if isinstance(it, dict)]
    return []


def _fetch_author_book_count_unsigned(
    author_id: str,
    timeout: float = 2.4,
    data_dir: Path | str | None = None,
) -> int | None:
    if not author_id:
        return None
    dev = get_device_session(data_dir=data_dir, force_rotate=False)
    q = f"aid={APP_AID}&iid=1&version_code=999&user_id={urllib.parse.quote(str(author_id))}"
    headers = {
        "User-Agent": dev["userAgent"],
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    }
    obj = _authorized_http_json(f"https://{HOST_USER_A}{PATH_AUTHOR_BOOKS}?{q}", headers=headers, timeout=timeout)
    data = obj.get("data") if isinstance(obj, dict) else None
    if isinstance(data, dict):
        return _safe_nonneg_int(data.get("total"))
    return None


def _fetch_single_author_profile(
    author_id: str,
    timeout: float = 2.4,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    network.check_authorization()
    level_txt = ""
    try:
        obj = _signed_api_json(
            host=HOST_USER_A,
            path=PATH_AUTHOR_BASIC,
            extra_params={"user_id": author_id},
            timeout=timeout,
            data_dir=data_dir,
        )
        data = obj.get("data") if isinstance(obj, dict) else None
        titles = data.get("user_title_infos") if isinstance(data, dict) else None
        if isinstance(titles, list) and titles and isinstance(titles[0], dict):
            level_txt = str(titles[0].get("title_text") or "").strip()
    except Exception as exc:
        if network.is_authorization_error(exc):
            raise

    book_cnt: int | None = None
    try:
        book_cnt = _fetch_author_book_count_unsigned(author_id, timeout=timeout, data_dir=data_dir)
    except Exception as exc:
        if network.is_authorization_error(exc):
            raise

    rec = {
        "author_id": author_id,
        "author_level": level_txt or "",
        "book_count": book_cnt,
        "cached_at": int(time.time()),
    }
    root = _cache_root(data_dir)
    if root is not None and (level_txt or book_cnt is not None):
        safe_aid = re.sub(r"[^a-zA-Z0-9_-]+", "_", author_id)[:80]
        if safe_aid:
            _atomic_write_json(root / "authors" / f"{safe_aid}.json", rec)
    return rec


def _fetch_book_comment_cnt(
    book_id: str,
    timeout: float = 2.4,
    data_dir: Path | str | None = None,
) -> int | None:
    network.check_authorization()
    body_obj = {
        "business_param": {
            "book_id": book_id,
            "item_count": 0,
            "max_item_count": 0,
            "need_count": True,
            "para_index": 0,
            "read_item_count": 0,
            "req_type": 0,
        },
        "comment_source": 1,
        "comment_type": 2,
        "count": 3,
        "group_id": book_id,
        "group_type": 1,
        "server_channel": 19,
        "sort": 1,
    }
    try:
        obj = _signed_api_json(
            host=HOST_DETAIL_B,
            path=f"{PATH_COMMENT_PREFIX}{book_id}/v1",
            extra_params={},
            post_obj=body_obj,
            timeout=timeout,
            data_dir=data_dir,
        )
        data = obj.get("data") if isinstance(obj, dict) else None
        extra = data.get("extra") if isinstance(data, dict) else None
        if isinstance(extra, dict):
            return _safe_nonneg_int(extra.get("score_cnt"))
    except Exception as exc:
        if network.is_authorization_error(exc):
            raise
    return None


def _fetch_book_urge_cnt(
    book_id: str,
    item_id: str,
    timeout: float = 2.4,
    data_dir: Path | str | None = None,
) -> int | None:
    network.check_authorization()
    if not book_id or not item_id:
        return None
    try:
        obj = _signed_api_json(
            host=HOST_UGC_C,
            path=PATH_URGE_UPDATE,
            extra_params={"book_id": book_id, "item_id": item_id},
            timeout=timeout,
            data_dir=data_dir,
        )
        data = obj.get("data") if isinstance(obj, dict) else None
        if isinstance(data, dict):
            return _safe_nonneg_int(data.get("total_cnt"))
    except Exception as exc:
        if network.is_authorization_error(exc):
            raise
    return None


# ---------------------------------------------------------------------------
# 4. Safe Numeric Parsing & Per-Book Telemetry + DHRS Computation
# ---------------------------------------------------------------------------


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return lo if val < lo else (hi if val > hi else val)


def _clamp01(val: float) -> float:
    return _clamp(val, 0.0, 1.0)


def _round_or_none(val: float | None, digits: int = 4) -> float | None:
    if val is None or isinstance(val, bool) or not math.isfinite(val):
        return None
    return round(float(val), digits)


def parse_numeric_metric(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        f = float(raw)
        return f if math.isfinite(f) else None
    s = str(raw).strip()
    if not s or s in ("--", "—", "null", "undefined", "未知", "缺失", "未披露"):
        return None
    cleaned = re.sub(r"[\s,，]+", "", s)
    mult = 1.0
    if "亿" in cleaned:
        mult = 100_000_000.0
        cleaned = cleaned.split("亿", 1)[0]
    elif "万" in cleaned:
        mult = 10_000.0
        cleaned = cleaned.split("万", 1)[0]
    elif cleaned.endswith("%"):
        mult = 0.01
        cleaned = cleaned[:-1]
    else:
        cleaned = re.sub(r"(?:字|本|章|人|次|分|票|天|端)+$", "", cleaned)
    match = re.match(r"^[+-]?\d+(?:\.\d+)?$", cleaned)
    if not match:
        return None
    val = float(match.group(0)) * mult
    return val if math.isfinite(val) else None


def _safe_nonneg_int(raw: Any) -> int | None:
    val = parse_numeric_metric(raw)
    if val is None or val < 0:
        return None
    return int(round(val))


def _safe_positive_score(raw: Any) -> float | None:
    val = parse_numeric_metric(raw)
    if val is None or val <= 0 or val > 10.0:
        return None
    return round(val, 1)


def _clean_str(val: Any, max_len: int = 120) -> str:
    if val is None or isinstance(val, bool):
        return ""
    s = str(val).strip()
    if not s or s in ("--", "—", "null", "undefined", "未知", "未披露"):
        return ""
    return s[:max_len]


def _split_tags(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [s for x in raw if (s := _clean_str(x, 60))]
    s = _clean_str(raw, 400)
    if not s:
        return []
    return [p.strip() for p in re.split(r"[,，、;\s]+", s) if p.strip()]


def parse_author_tier(raw_level: Any, raw_book_count: Any = None) -> dict[str, Any]:
    lvl_str = _clean_str(raw_level, 60)
    book_count = _safe_nonneg_int(raw_book_count)
    is_matrix = book_count is not None and book_count >= 15

    if "金番" in lvl_str:
        return {
            "label": "金番",
            "level_num": 7,
            "is_hall_of_fame": True,
            "is_matrix": is_matrix,
            "is_newcomer": False,
            "is_lv1_to_4": False,
            "book_count": book_count,
        }
    if "殿堂" in lvl_str:
        return {
            "label": "殿堂",
            "level_num": 6,
            "is_hall_of_fame": True,
            "is_matrix": is_matrix,
            "is_newcomer": False,
            "is_lv1_to_4": False,
            "book_count": book_count,
        }
    match = re.search(r"Lv\.?\s*(\d+)", lvl_str, re.I)
    if not match and lvl_str.isdigit():
        match = re.match(r"^(\d+)$", lvl_str)
    if match:
        num = int(match.group(1))
        is_hof = num >= 6
        is_lv1_to_4 = 0 <= num <= 4
        is_newcomer = (
            not is_hof
            and not is_matrix
            and (
                (0 <= num <= 3 and (book_count is None or book_count <= 4))
                or (num == 4 and book_count is not None and 1 <= book_count <= 2)
            )
        )
        return {
            "label": f"Lv.{num}",
            "level_num": num,
            "is_hall_of_fame": is_hof,
            "is_matrix": is_matrix,
            "is_newcomer": is_newcomer,
            "is_lv1_to_4": is_lv1_to_4,
            "book_count": book_count,
        }

    short = lvl_str.replace("作者", "").replace("作家", "").strip() or None
    is_newcomer_by_books = not is_matrix and book_count is not None and 1 <= book_count <= 2
    return {
        "label": short,
        "level_num": None,
        "is_hall_of_fame": False,
        "is_matrix": is_matrix,
        "is_newcomer": is_newcomer_by_books,
        "is_lv1_to_4": False,
        "book_count": book_count,
    }


def _extract_book_metric(book: dict[str, Any], metric_name: str) -> int | None:
    metrics = book.get("metrics")
    if not isinstance(metrics, list):
        return None
    for item in metrics:
        if not isinstance(item, dict) or item.get("name") != metric_name:
            continue
        raw_val = item.get("value")
        unit = str(item.get("unit") or "")
        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
            mult = 10000 if unit.startswith("万") else (100000000 if unit.startswith("亿") else 1)
            return _safe_nonneg_int(raw_val * mult)
        if isinstance(raw_val, str):
            text = raw_val.strip()
            if unit.startswith("万") and "万" not in text and "亿" not in text:
                text = text + "万"
            elif unit.startswith("亿") and "亿" not in text:
                text = text + "亿"
            return _safe_nonneg_int(text)
    return None


def _resolve_enum(code: str, mapping: dict[str, str], unknown_prefix: str = "") -> str | None:
    c = _clean_str(code, 40)
    if not c:
        return None
    if c in mapping:
        return mapping[c]
    if unknown_prefix:
        return f"{unknown_prefix}({c})"
    return c


def compute_book_telemetry(
    raw_ext: dict[str, Any] | None,
    *,
    book: dict[str, Any] | None = None,
    tier: str | None = None,
) -> dict[str, Any]:
    """Compute the normalized 16 Fanqie deep metrics + 4 derived metrics + filter flags."""
    src = dict(raw_ext) if isinstance(raw_ext, dict) else {}
    book_obj = book if isinstance(book, dict) else {}

    # Support re-hydrating from an already-normalized telemetry dict as well as raw Fanqie API fields.
    score = _safe_positive_score(src.get("score"))
    urge_count = _safe_nonneg_int(
        src.get("urge_count") if src.get("urge_count") is not None else src.get("urge_update")
    )
    click_count = _safe_nonneg_int(
        src.get("click_count") if src.get("click_count") is not None else src.get("read_count_all")
    )
    shelf_count = _safe_nonneg_int(
        src.get("shelf_count") if src.get("shelf_count") is not None else src.get("shelf_cnt_history")
    )
    read_count_14d = _safe_nonneg_int(
        src.get("read_count_14d") if src.get("read_count_14d") is not None else src.get("reader_uv_14day")
    )
    read_count_30d = _safe_nonneg_int(
        src.get("read_count_30d") if src.get("read_count_30d") is not None else src.get("read_dcnt_30d")
    )
    shelf_count_14d = _safe_nonneg_int(
        src.get("shelf_count_14d") if src.get("shelf_count_14d") is not None else src.get("add_shelf_count_14d")
    )
    comment_count = _safe_nonneg_int(
        src.get("comment_count") if src.get("comment_count") is not None else src.get("score_cnt")
    )
    listen_count_14d = _safe_nonneg_int(
        src.get("listen_count_14d") if src.get("listen_count_14d") is not None else src.get("listen_uv_14day")
    )
    listen_count_30d = _safe_nonneg_int(
        src.get("listen_count_30d") if src.get("listen_count_30d") is not None else src.get("listen_uv_30day")
    )

    author_info = parse_author_tier(
        src.get("author_level"),
        src.get("author_book_count") if src.get("author_book_count") is not None else src.get("book_count"),
    )
    author_level = author_info["label"]
    author_book_count = author_info["book_count"]

    cs_code = _clean_str(
        src.get("cold_start_group_code")
        if src.get("cold_start_group_code") is not None
        else src.get("major_coldstart"),
        20,
    )
    cold_start_group = (
        _clean_str(src.get("cold_start_group"), 40)
        or _resolve_enum(cs_code, COLD_START_GROUP_ENUM, unknown_prefix="特殊批次")
    )
    if not cs_code and cold_start_group:
        for k, v in COLD_START_GROUP_ENUM.items():
            if cold_start_group.startswith(v):
                cs_code = k
                break

    cs_audit_code = _clean_str(
        src.get("cold_start_audit_code")
        if src.get("cold_start_audit_code") is not None
        else src.get("cold_start_audit_status"),
        20,
    )
    cold_start_audit = (
        _clean_str(src.get("cold_start_audit"), 40)
        or _resolve_enum(cs_audit_code, COLD_START_AUDIT_ENUM)
    )
    if not cs_audit_code and cold_start_audit:
        for k, v in COLD_START_AUDIT_ENUM.items():
            if cold_start_audit.startswith(v):
                cs_audit_code = k
                break

    risk_code = _clean_str(
        src.get("risk_level_code") if src.get("risk_level_code") is not None else src.get("risk_rate"),
        20,
    )
    qual_code = _clean_str(src.get("quality_rate"), 20)
    aud_ignore_code = _clean_str(src.get("audit_ignore"), 20)
    rec_quota_code = _clean_str(src.get("recommend_count_level"), 20)
    op_tags = set(_split_tags(src.get("op_tag")) + _split_tags(src.get("audit_op_tag")))
    frozen_code = _clean_str(src.get("frozen_status"), 10)
    tomato_status_code = _clean_str(src.get("tomato_book_status"), 10)
    search_vis = str(src.get("book_search_visible") or "true").strip().lower() != "false"
    cn_valid = str(src.get("valid_in_cn_region") or "true").strip().lower() != "false"

    has_hidden_demotion = bool(qual_code in ("20", "30") or "1735" in op_tags)
    base_risk_label = _clean_str(src.get("risk_level"), 40) or _resolve_enum(risk_code, RISK_LEVEL_ENUM)
    if base_risk_label and has_hidden_demotion and "降权" not in base_risk_label and "限流" not in base_risk_label:
        risk_level = f"{base_risk_label} · 降权观察"
    else:
        risk_level = base_risk_label
    if not risk_code and risk_level:
        for k, v in RISK_LEVEL_ENUM.items():
            if risk_level.startswith(v):
                risk_code = k
                break

    raw_ip = src.get("ip_adaptation") if "ip_adaptation" in src else src.get("fanqie_ip_adaptation")
    ip_adaptation = bool(raw_ip is True or str(raw_ip or "").strip() == "1")

    # Word count & chapter count for DHRS body-lean calibration
    word_count = _safe_nonneg_int(
        src.get("word_count") if src.get("word_count") is not None else src.get("word_number")
    )
    if word_count is None:
        word_count = _extract_book_metric(book_obj, "字数")
    serial_count = _safe_nonneg_int(
        src.get("chapter_count") if src.get("chapter_count") is not None else src.get("serial_count")
    )
    c_eff: float | None = None
    if (serial_count and serial_count > 0) or (word_count and word_count > 0):
        c_eff = round(max(float(serial_count or 0), float(word_count or 0) / 2500.0), 1)

    # Conversion & audio ratios (0 NaN / 0 Infinity guardrails)
    click_to_shelf_rate: float | None = None
    if click_count is not None and click_count > 0 and shelf_count is not None:
        click_to_shelf_rate = _round_or_none(_clamp(shelf_count / click_count, 0.0, _RATIO_CAP), 4)

    shelf_14d_to_read_14d: float | None = None
    if read_count_14d is not None and read_count_14d > 0 and shelf_count_14d is not None:
        shelf_14d_to_read_14d = _round_or_none(_clamp(shelf_count_14d / read_count_14d, 0.0, _RATIO_CAP), 4)

    read_to_shelf_rate = (
        shelf_14d_to_read_14d if shelf_14d_to_read_14d is not None else click_to_shelf_rate
    )

    recent_14d_shelf_share: float | None = None
    if shelf_count is not None and shelf_count > 0 and shelf_count_14d is not None:
        recent_14d_shelf_share = _round_or_none(_clamp(shelf_count_14d / shelf_count, 0.0, _RATIO_CAP), 4)

    read_acceleration: float | None = None
    if read_count_30d is not None and read_count_30d > 0 and read_count_14d is not None:
        read_acceleration = _round_or_none(_clamp(read_count_14d / read_count_30d, 0.0, _RATIO_CAP), 4)

    listen_ratio_14d: float | None = None
    if read_count_14d is not None and read_count_14d > 0 and listen_count_14d is not None:
        listen_ratio_14d = _round_or_none(_clamp(listen_count_14d / read_count_14d, 0.0, _RATIO_CAP), 4)
    listen_ratio_30d: float | None = None
    if read_count_30d is not None and read_count_30d > 0 and listen_count_30d is not None:
        listen_ratio_30d = _round_or_none(_clamp(listen_count_30d / read_count_30d, 0.0, _RATIO_CAP), 4)
    listen_ratio = listen_ratio_14d if listen_ratio_14d is not None else listen_ratio_30d

    has_any_deep_metric = any(
        val is not None
        for val in (
            score,
            urge_count,
            click_count,
            shelf_count,
            read_count_14d,
            read_count_30d,
            shelf_count_14d,
            comment_count,
            listen_count_14d,
            listen_count_30d,
            author_level,
            author_book_count,
            cold_start_group,
            risk_level,
            cold_start_audit,
        )
    ) or ip_adaptation

    resolved_tier = tier or (
        "L3_FULL"
        if (
            (read_count_14d is not None or click_count is not None)
            and (author_level is not None or comment_count is not None or urge_count is not None)
        )
        else ("L3_CORE" if has_any_deep_metric else "L1_LIST")
    )

    is_mainstream_pool = cs_code in MAINSTREAM_COLD_START_CODES
    is_legacy_pool = cs_code in LEGACY_COLD_START_CODES
    is_imported_pool = cs_code in IMPORTED_COLD_START_CODES
    is_high_audio = bool(listen_ratio is not None and listen_ratio >= 0.22)

    is_hard_risk = bool(
        risk_code in ("5", "6")
        or qual_code in ("20", "30")
        or "1735" in op_tags
        or frozen_code == "1"
        or tomato_status_code == "3"
        or not search_vis
        or not cn_valid
    )
    is_silent_cs2 = cs_audit_code == "2"
    is_audit_sandbox = aud_ignore_code == "1"
    is_quota_idling = bool(
        (rec_quota_code == "50" and read_count_14d is not None and 0 < read_count_14d < 8000)
        or (rec_quota_code == "40" and read_count_14d is not None and 0 < read_count_14d < 2500)
    )
    is_clickbait_cliff = bool(
        (click_count is not None and click_count >= 80000 and click_to_shelf_rate is not None and click_to_shelf_rate < 0.095)
        or (
            read_count_30d is not None
            and read_count_30d >= 100000
            and read_acceleration is not None
            and read_acceleration < 0.38
            and click_to_shelf_rate is not None
            and click_to_shelf_rate < 0.12
        )
    )

    dhrs_score: float | None = None
    archetype: str | None = None
    archetype_label: str | None = None
    is_dark_horse = False

    if has_any_deep_metric:
        pre_dhrs = parse_numeric_metric(src.get("dhrs_score"))
        pre_arch = _clean_str(src.get("archetype"), 20)
        has_raw_api_fields = any(
            k in src for k in ("reader_uv_14day", "read_count_all", "major_coldstart", "shelf_cnt_history")
        )
        if not has_raw_api_fields and pre_dhrs is not None and 0.0 <= pre_dhrs <= 100.0 and pre_arch in ARCHETYPE_LABELS:
            dhrs_score = round(pre_dhrs, 1)
            archetype = pre_arch
        else:
            dhrs_score = _compute_dhrs_score(
                author_info=author_info,
                cs_code=cs_code,
                cs_audit_code=cs_audit_code,
                c_eff=c_eff,
                shelf_count_14d=shelf_count_14d,
                recent_14d_shelf_share=recent_14d_shelf_share,
                read_acceleration=read_acceleration,
                click_to_shelf_rate=click_to_shelf_rate,
                shelf_14d_to_read_14d=shelf_14d_to_read_14d,
                risk_code=risk_code,
                is_hard_risk=is_hard_risk,
                is_clickbait_cliff=is_clickbait_cliff,
                is_silent_cs2=is_silent_cs2,
                is_quota_idling=is_quota_idling,
                is_audit_sandbox=is_audit_sandbox,
            )
            archetype = _classify_archetype(
                author_info=author_info,
                cs_code=cs_code,
                c_eff=c_eff,
                serial_count=serial_count,
                click_to_shelf_rate=click_to_shelf_rate,
                read_to_shelf_rate=read_to_shelf_rate,
                recent_14d_shelf_share=recent_14d_shelf_share,
                listen_ratio=listen_ratio,
                listen_count_14d=listen_count_14d,
                listen_count_30d=listen_count_30d,
                dhrs_score=dhrs_score,
                risk_code=risk_code,
                is_hard_risk=is_hard_risk,
                is_silent_cs2=is_silent_cs2,
                is_quota_idling=is_quota_idling,
                is_audit_sandbox=is_audit_sandbox,
                is_clickbait_cliff=is_clickbait_cliff,
                is_mainstream_pool=is_mainstream_pool,
                is_legacy_pool=is_legacy_pool,
                is_imported_pool=is_imported_pool,
            )
        archetype_label = ARCHETYPE_LABELS.get(archetype)
        is_dark_horse = bool(
            archetype in ("S", "S+T")
            or (
                dhrs_score >= 68.0
                and archetype not in ("W", "W-Matrix", "R")
                and (author_info["is_newcomer"] or author_info["is_lv1_to_4"])
            )
        )

    return {
        "score": score,
        "urge_count": urge_count,
        "click_count": click_count,
        "shelf_count": shelf_count,
        "read_count_14d": read_count_14d,
        "read_count_30d": read_count_30d,
        "shelf_count_14d": shelf_count_14d,
        "comment_count": comment_count,
        "listen_count_14d": listen_count_14d,
        "listen_count_30d": listen_count_30d,
        "author_level": author_level,
        "author_book_count": author_book_count,
        "cold_start_group": cold_start_group,
        "cold_start_group_code": cs_code or None,
        "risk_level": risk_level,
        "risk_level_code": risk_code or None,
        "cold_start_audit": cold_start_audit,
        "cold_start_audit_code": cs_audit_code or None,
        "ip_adaptation": ip_adaptation,
        "dhrs_score": dhrs_score,
        "is_dark_horse": is_dark_horse,
        "read_to_shelf_rate": read_to_shelf_rate,
        "click_to_shelf_rate": click_to_shelf_rate,
        "listen_ratio": listen_ratio,
        "is_newcomer": bool(author_info["is_newcomer"]),
        "is_mainstream_pool": is_mainstream_pool,
        "is_high_audio": is_high_audio,
        "archetype": archetype,
        "archetype_label": archetype_label,
        "tier": resolved_tier,
    }


def _compute_dhrs_score(
    *,
    author_info: dict[str, Any],
    cs_code: str,
    cs_audit_code: str,
    c_eff: float | None,
    shelf_count_14d: int | None,
    recent_14d_shelf_share: float | None,
    read_acceleration: float | None,
    click_to_shelf_rate: float | None,
    shelf_14d_to_read_14d: float | None,
    risk_code: str,
    is_hard_risk: bool,
    is_clickbait_cliff: bool,
    is_silent_cs2: bool,
    is_quota_idling: bool,
    is_audit_sandbox: bool,
) -> float:
    """Closed-form DHRS (0.0~100.0) ported identically from telemetry_analytics.mjs."""
    lvl = author_info["level_num"]
    if author_info["is_hall_of_fame"]:
        a_lvl = 0.0
    elif lvl is not None:
        if lvl <= 1:
            a_lvl = 25.0
        elif lvl == 2:
            a_lvl = 24.0
        elif lvl == 3:
            a_lvl = 21.0
        elif lvl == 4:
            a_lvl = 17.0
        else:
            a_lvl = 8.0
    else:
        a_lvl = 10.0

    bc = author_info["book_count"]
    if bc is None or bc <= 0:
        a_cnt = 6.0
    elif bc == 1:
        a_cnt = 15.0
    elif bc == 2:
        a_cnt = 14.0
    elif bc == 3:
        a_cnt = 13.0
    elif bc == 4:
        a_cnt = 11.0
    elif bc == 5:
        a_cnt = 10.0
    elif bc == 6:
        a_cnt = 8.0
    elif bc <= 10:
        a_cnt = 4.0
    elif bc <= 14:
        a_cnt = 2.0
    else:
        a_cnt = 0.0

    if cs_code == "11":
        p_pool = 20.0 if cs_audit_code == "3" else (12.0 if cs_audit_code == "2" else 16.0)
    elif cs_code == "40":
        p_pool = 16.0 if (c_eff is None or c_eff <= 300) else 8.0
    elif cs_code in LEGACY_COLD_START_CODES or cs_code in IMPORTED_COLD_START_CODES:
        p_pool = 0.0
    elif cs_code:
        p_pool = 8.0
    else:
        p_pool = 12.0

    if c_eff is None or c_eff <= 0:
        s_lean = 8.0
    elif c_eff <= 140:
        s_lean = 15.0
    elif c_eff <= 250:
        s_lean = 15.0 - ((c_eff - 140.0) / 110.0) * 5.0
    elif c_eff <= 500:
        s_lean = 10.0 - ((c_eff - 250.0) / 250.0) * 7.0
    elif c_eff <= 800:
        s_lean = 3.0 - ((c_eff - 500.0) / 300.0) * 3.0
    else:
        s_lean = 0.0

    g_burst = 0.0
    g_vol = 0.0
    g_acc = 0.0
    g_conv = 0.0

    eff_chap = max(70.0, c_eff if (c_eff is not None and c_eff > 0) else 70.0)
    beta_star = _clamp(55.0 / eff_chap, 0.22, 0.78)
    s14 = float(shelf_count_14d or 0)
    vol_guard = _clamp(s14 / 4000.0, 0.25, 1.0)
    if recent_14d_shelf_share is not None:
        g_burst = 8.0 * _clamp01((recent_14d_shelf_share - 0.03) / max(0.01, beta_star - 0.03)) * vol_guard
    if s14 > 0:
        g_vol = 5.0 * _clamp01((math.log(max(1.0, s14)) - math.log(2000.0)) / (math.log(50000.0) - math.log(2000.0)))
    if read_acceleration is not None:
        g_acc = 5.0 * _clamp01((read_acceleration - 0.45) / 0.45)
    if click_to_shelf_rate is not None or shelf_14d_to_read_14d is not None:
        csr = click_to_shelf_rate if click_to_shelf_rate is not None else (shelf_14d_to_read_14d or 0.0)
        srr = shelf_14d_to_read_14d if shelf_14d_to_read_14d is not None else (click_to_shelf_rate or 0.0)
        conv_mix = 0.6 * csr + 0.4 * srr
        g_conv = 7.0 * _clamp01((conv_mix - 0.09) / 0.14)

    raw_base = a_lvl + a_cnt + p_pool + s_lean + g_burst + g_vol + g_acc + g_conv

    gamma = 1.0
    if is_hard_risk or risk_code == "4":
        gamma = min(gamma, 0.25)
    if cs_code in LEGACY_COLD_START_CODES or cs_code in IMPORTED_COLD_START_CODES or author_info["is_hall_of_fame"]:
        gamma = min(gamma, 0.45)
    if is_clickbait_cliff:
        gamma = min(gamma, 0.55)
    if is_silent_cs2 or is_quota_idling or is_audit_sandbox:
        gamma = min(gamma, 0.70)

    return round(_clamp(gamma * raw_base, 0.0, 100.0), 1)


def _classify_archetype(
    *,
    author_info: dict[str, Any],
    cs_code: str,
    c_eff: float | None,
    serial_count: int | None,
    click_to_shelf_rate: float | None,
    read_to_shelf_rate: float | None,
    recent_14d_shelf_share: float | None,
    listen_ratio: float | None,
    listen_count_14d: int | None,
    listen_count_30d: int | None,
    dhrs_score: float,
    risk_code: str,
    is_hard_risk: bool,
    is_silent_cs2: bool,
    is_quota_idling: bool,
    is_audit_sandbox: bool,
    is_clickbait_cliff: bool,
    is_mainstream_pool: bool,
    is_legacy_pool: bool,
    is_imported_pool: bool,
) -> str:
    qualifies_audio = bool(
        listen_ratio is not None
        and listen_ratio >= 0.40
        and (
            (listen_count_30d is not None and listen_count_30d >= 30000)
            or (listen_count_30d is None and listen_count_14d is not None and listen_count_14d >= 15000)
        )
    )
    if is_hard_risk or risk_code == "4" or is_silent_cs2 or is_quota_idling or is_audit_sandbox or is_clickbait_cliff:
        return "R"

    lvl = author_info["level_num"]
    bc = author_info["book_count"]
    is_lv5_old_stock = bool(lvl is not None and lvl >= 5 and recent_14d_shelf_share is not None and recent_14d_shelf_share < 0.06)
    is_mega_old = bool(c_eff is not None and c_eff > 500)
    if author_info["is_hall_of_fame"] or is_legacy_pool or is_imported_pool or is_mega_old or is_lv5_old_stock or author_info["is_matrix"]:
        if author_info["is_matrix"] and not author_info["is_hall_of_fame"] and not is_legacy_pool:
            return "W-Matrix"
        return "W"

    eligible_newcomer = bool(
        author_info["is_lv1_to_4"] or (lvl is None and bc is not None and 1 <= bc <= 3)
    )
    conv = click_to_shelf_rate if click_to_shelf_rate is not None else read_to_shelf_rate
    book_purity = bool(
        bc is None
        or bc <= 3
        or (lvl is not None and lvl <= 3 and bc <= 5 and conv is not None and conv >= 0.15)
    )
    lean_scale = bool((serial_count is None or serial_count < 250) and (c_eff is None or c_eff <= 260))

    if cs_code:
        qualifies_s = bool(
            is_mainstream_pool
            and eligible_newcomer
            and lean_scale
            and book_purity
            and (conv is None or conv >= 0.12)
            and dhrs_score >= 75.0
        )
    else:
        qualifies_s = bool(
            eligible_newcomer
            and lean_scale
            and book_purity
            and (conv is None or conv >= 0.10)
            and dhrs_score >= 75.0
        )

    if qualifies_s:
        return "S+T" if qualifies_audio else "S"
    if qualifies_audio:
        return "T"
    return "A"


def clean_persisted_telemetry(raw: Any, book: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Validate and sanitize a book.telemetry dictionary before saving a snapshot."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return None
    return compute_book_telemetry(raw, book=book, tier=_clean_str(raw.get("tier"), 30) or None)


# ---------------------------------------------------------------------------
# 5. Two-Stage Polite Batch Enrichment with Graceful Fallback
# ---------------------------------------------------------------------------


def normalize_fanqie_book_ids(raw_ids: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_ids:
        clean = re.sub(r"^fanqie_", "", str(item or "").strip())
        if re.fullmatch(r"\d{5,30}", clean) and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def fetch_fanqie_telemetry_map(
    book_ids: list[str],
    *,
    data_dir: Path | str | None = None,
    with_extras: bool = True,
    cache_only: bool = False,
    max_extras_books: int = 60,
    timeout_sec: float = 6.5,
) -> dict[str, dict[str, Any]]:
    """Fetch raw Fanqie telemetry records keyed by book_id with bounded TTL caching.

    Authorization errors from ``fagao.network`` propagate immediately; any upstream
    network timeout or partial sub-call failure degrades gracefully to cached or empty data.
    """
    clean_ids = normalize_fanqie_book_ids(book_ids)
    if not clean_ids:
        return {}
    if not cache_only:
        network.check_authorization()

    t0 = time.monotonic()
    root = _cache_root(data_dir)
    books_cache_dir = (root / "books") if root is not None else None
    authors_cache_dir = (root / "authors") if root is not None else None

    cached_entries: dict[str, tuple[dict[str, Any], float]] = {}
    to_fetch_ids: list[str] = []

    for bid in clean_ids:
        c_obj, c_age = _read_json_with_age((books_cache_dir / f"{bid}.json") if books_cache_dir else None)
        if c_obj and isinstance(c_obj.get("raw"), dict):
            cached_entries[bid] = (c_obj, c_age)
            has_ext = bool(c_obj.get("has_extras"))
            if c_age <= BOOK_FRESH_TTL_SEC and (not with_extras or has_ext):
                continue
        if not cache_only:
            to_fetch_ids.append(bid)

    live_raw_map: dict[str, dict[str, Any]] = {}

    # Stage 1: Batch multi-detail/v/ (chunks of 25 book IDs, max 3 workers)
    if to_fetch_ids and not cache_only:
        chunks = [to_fetch_ids[i : i + 25] for i in range(0, len(to_fetch_ids), 25)]
        s1_timeout = min(3.8, max(1.8, timeout_sec * 0.55))
        if len(chunks) == 1:
            try:
                for item in _fetch_multi_detail_chunk(chunks[0], timeout=s1_timeout, data_dir=data_dir):
                    bid = str(item.get("book_id") or "").strip()
                    if bid:
                        live_raw_map[bid] = item
            except Exception as exc:
                if network.is_authorization_error(exc):
                    raise
        else:
            guarded_chunk = network.authorized_callable(_fetch_multi_detail_chunk)
            pool = ThreadPoolExecutor(max_workers=min(3, len(chunks)))
            try:
                futs = [pool.submit(guarded_chunk, ch, s1_timeout, data_dir) for ch in chunks]
                done_futs, pending_futs = wait(futs, timeout=s1_timeout + 1.2)
                for p in pending_futs:
                    p.cancel()
                for fut in done_futs:
                    try:
                        for item in fut.result():
                            bid = str(item.get("book_id") or "").strip()
                            if bid:
                                live_raw_map[bid] = item
                    except Exception as exc:
                        if network.is_authorization_error(exc):
                            for other in futs:
                                other.cancel()
                            raise
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

    # Stage 2: Polite bounded extras (author level/books, comment count, urge count)
    extras_complete: set[str] = set()
    if live_raw_map and with_extras and not cache_only:
        network.check_authorization()
        elapsed = time.monotonic() - t0
        extras_budget = max(1.5, min(3.8, timeout_sec - elapsed + 0.5))
        req_timeout = min(2.4, max(1.2, extras_budget * 0.8))

        target_bids = [bid for bid in clean_ids if bid in live_raw_map][: max(1, max_extras_books)]
        author_cache_map: dict[str, dict[str, Any]] = {}
        needed_authors: list[str] = []
        seen_aids: set[str] = set()

        for bid in target_bids:
            aid = str(live_raw_map[bid].get("author_id") or "").strip()
            if not aid or aid in seen_aids:
                continue
            seen_aids.add(aid)
            safe_aid = re.sub(r"[^a-zA-Z0-9_-]+", "_", aid)[:80]
            a_obj, a_age = _read_json_with_age(
                (authors_cache_dir / f"{safe_aid}.json") if (authors_cache_dir and safe_aid) else None
            )
            if a_obj and a_age <= AUTHOR_FRESH_TTL_SEC and (a_obj.get("author_level") or a_obj.get("book_count") is not None):
                author_cache_map[aid] = a_obj
            else:
                if a_obj and a_age <= AUTHOR_SWR_TTL_SEC:
                    author_cache_map[aid] = a_obj
                needed_authors.append(aid)

        guarded_author = network.authorized_callable(_fetch_single_author_profile)
        guarded_comment = network.authorized_callable(_fetch_book_comment_cnt)
        guarded_urge = network.authorized_callable(_fetch_book_urge_cnt)

        pool = ThreadPoolExecutor(max_workers=8)
        try:
            author_futs = {pool.submit(guarded_author, aid, req_timeout, data_dir): aid for aid in needed_authors}
            comment_futs = {}
            urge_futs = {}

            for bid in target_bids:
                raw_b = live_raw_map[bid]
                comment_futs[pool.submit(guarded_comment, bid, req_timeout, data_dir)] = bid
                item_id = str(raw_b.get("last_chapter_item_id") or "").strip()
                prev_pair = cached_entries.get(bid)
                reused_urge = False
                if prev_pair and item_id:
                    prev_raw = prev_pair[0].get("raw") or {}
                    if (
                        prev_pair[1] <= URGE_REUSE_TTL_SEC
                        and str(prev_raw.get("last_chapter_item_id") or "") == item_id
                        and prev_raw.get("urge_update") is not None
                    ):
                        raw_b["urge_update"] = prev_raw["urge_update"]
                        reused_urge = True
                if item_id and not reused_urge:
                    urge_futs[pool.submit(guarded_urge, bid, item_id, req_timeout, data_dir)] = bid

            all_futs = [*author_futs.keys(), *comment_futs.keys(), *urge_futs.keys()]
            done_set, pending_set = wait(all_futs, timeout=extras_budget)
            for p in pending_set:
                p.cancel()

            for fut, aid in author_futs.items():
                if fut in done_set:
                    try:
                        author_cache_map[aid] = fut.result()
                    except Exception as exc:
                        if network.is_authorization_error(exc):
                            raise

            for fut, bid in comment_futs.items():
                if fut in done_set:
                    try:
                        sc = fut.result()
                        if sc is not None:
                            live_raw_map[bid]["score_cnt"] = sc
                    except Exception as exc:
                        if network.is_authorization_error(exc):
                            raise

            for fut, bid in urge_futs.items():
                if fut in done_set:
                    try:
                        uc = fut.result()
                        if uc is not None:
                            live_raw_map[bid]["urge_update"] = uc
                    except Exception as exc:
                        if network.is_authorization_error(exc):
                            raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        for bid, raw_b in live_raw_map.items():
            aid = str(raw_b.get("author_id") or "").strip()
            prev_raw = (cached_entries[bid][0].get("raw") or {}) if bid in cached_entries else {}
            a_rec = author_cache_map.get(aid) or {}
            if a_rec.get("author_level"):
                raw_b["author_level"] = a_rec["author_level"]
            elif prev_raw.get("author_level"):
                raw_b["author_level"] = prev_raw["author_level"]

            if a_rec.get("book_count") is not None:
                raw_b["book_count"] = a_rec["book_count"]
            elif prev_raw.get("book_count") is not None:
                raw_b["book_count"] = prev_raw["book_count"]

            if raw_b.get("score_cnt") is None and prev_raw.get("score_cnt") is not None:
                raw_b["score_cnt"] = prev_raw["score_cnt"]
            if raw_b.get("urge_update") is None and prev_raw.get("urge_update") is not None:
                raw_b["urge_update"] = prev_raw["urge_update"]

            if (
                raw_b.get("author_level")
                or raw_b.get("book_count") is not None
                or raw_b.get("score_cnt") is not None
                or raw_b.get("urge_update") is not None
            ):
                extras_complete.add(bid)

    output: dict[str, dict[str, Any]] = {}
    for bid in clean_ids:
        if bid in live_raw_map:
            raw_b = live_raw_map[bid]
            has_ext = bid in extras_complete
            output[bid] = {"raw": raw_b, "tier": "L3_FULL" if has_ext else "L3_CORE"}
            if books_cache_dir is not None:
                _atomic_write_json(
                    books_cache_dir / f"{bid}.json",
                    {"book_id": bid, "has_extras": has_ext, "cached_at": int(time.time()), "raw": raw_b},
                )
        elif bid in cached_entries:
            c_obj, c_age = cached_entries[bid]
            if c_age <= BOOK_MAX_FALLBACK_SEC:
                has_ext = bool(c_obj.get("has_extras"))
                output[bid] = {"raw": dict(c_obj["raw"]), "tier": "L3_FULL" if has_ext else "L3_CORE"}
    return output


def enrich_fanqie_books(
    books: list[dict[str, Any]],
    *,
    data_dir: Path | str | None = None,
    with_extras: bool = True,
    cache_only: bool = False,
    timeout_sec: float = 6.5,
) -> list[dict[str, Any]]:
    """Enrich a list of Fanqie book dicts with ``book['telemetry']``, preserving original ranks."""
    if not books:
        return books
    book_ids = [str(b.get("id") or "").strip() for b in books if isinstance(b, dict) and b.get("id")]
    raw_map = fetch_fanqie_telemetry_map(
        book_ids,
        data_dir=data_dir,
        with_extras=with_extras,
        cache_only=cache_only,
        timeout_sec=timeout_sec,
    )
    for book in books:
        if not isinstance(book, dict):
            continue
        bid = str(book.get("id") or "").strip()
        entry = raw_map.get(bid)
        if entry is not None:
            book["telemetry"] = compute_book_telemetry(entry["raw"], book=book, tier=entry["tier"])
        elif isinstance(book.get("telemetry"), dict):
            book["telemetry"] = compute_book_telemetry(book["telemetry"], book=book)
    return books


# ---------------------------------------------------------------------------
# 6. Zero-LLM-Cost Deterministic Real-Time Track Insight Engine
# ---------------------------------------------------------------------------


def _fmt_cn_count(val: int | float | None) -> str:
    if val is None or not math.isfinite(float(val)):
        return "--"
    n = float(val)
    if abs(n) < 10000:
        return f"{int(round(n))}"
    return f"{n / 10000.0:.2f}万"


def _gini(values: list[float]) -> float:
    clean = sorted(v for v in values if v is not None and math.isfinite(v) and v >= 0)
    n = len(clean)
    if n <= 1:
        return 0.0
    total = sum(clean)
    if total <= 0:
        return 0.0
    weighted = sum((idx + 1) * val for idx, val in enumerate(clean))
    return round(_clamp01((2.0 * weighted) / (n * total) - (n + 1.0) / n), 4)


def build_fanqie_insights(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """Compute board-level deterministic Fanqie track insights without mutating inputs."""
    if not isinstance(snapshot, dict):
        return None
    platform = str(snapshot.get("platform") or "").strip().lower()
    if platform not in ("fanqie", "fanqie_recommend"):
        return None

    raw_books = snapshot.get("books")
    books_list = [b for b in (raw_books if isinstance(raw_books, list) else []) if isinstance(b, dict)]
    seen_ids: set[str] = set()
    unique_books: list[dict[str, Any]] = []
    for b in books_list:
        bid = str(b.get("id") or "").strip()
        if bid and bid not in seen_ids:
            seen_ids.add(bid)
            unique_books.append(b)

    sample_count = len(unique_books)

    def _unavailable_payload(filter_counts: dict[str, int]) -> dict[str, Any]:
        return {
            "available": False,
            "reason": "重新更新当前番茄榜单后即可查看 16 项深度数据与赛道开书洞见。",
            "sample_count": sample_count,
            "telemetry_count": 0,
            "traffic_light": {
                "level": "amber",
                "label": "深度数据待刷新",
                "summary": "当前为历史或基础书目快照，点击更新榜单后自动计算赛道拥挤度与开书洞见。",
            },
            "newcomer_breakout_rate": None,
            "newcomer_count": 0,
            "dark_horse_count": 0,
            "top_dark_horses": [],
            "median_read_14d": None,
            "median_shelf_14d": None,
            "median_read_to_shelf_rate": None,
            "avg_read_to_shelf_rate": None,
            "audio_penetration_rate": None,
            "high_audio_count": 0,
            "mainstream_pool_count": 0,
            "mainstream_pool_rate": None,
            "cold_start_distribution": [],
            "recommendations": [
                "当前快照尚未附带 16 项深度遥测指标，点击「更新」重新读取当前番茄分类榜后即可生成实时开书切入建议。",
                "支持按潜力黑马、新人突围、主流冷启动组与高听书盘一键筛选，筛选后每本书仍保留原榜名次。",
            ],
            "quick_filter_counts": filter_counts,
        }

    if not any(isinstance(b.get("telemetry"), dict) and b["telemetry"] for b in unique_books):
        return _unavailable_payload({
            "all": sample_count,
            "dark_horse": 0,
            "newcomer": 0,
            "mainstream_pool": 0,
            "high_audio": 0,
        })

    evaluated: list[tuple[dict[str, Any], dict[str, Any]]] = []
    telemetry_count = 0

    for b in unique_books:
        raw_tel = b.get("telemetry")
        if not isinstance(raw_tel, dict) or not raw_tel:
            continue
        tel = compute_book_telemetry(raw_tel, book=b)
        has_deep = tel["tier"] != "L1_LIST" or any(tel.get(k) is not None for k in TELEMETRY_METRIC_KEYS)
        if has_deep:
            telemetry_count += 1
        evaluated.append((b, tel))

    quick_filter_counts = {
        "all": sample_count,
        "dark_horse": sum(1 for _, t in evaluated if t["is_dark_horse"]),
        "newcomer": sum(1 for _, t in evaluated if t["is_newcomer"]),
        "mainstream_pool": sum(1 for _, t in evaluated if t["is_mainstream_pool"]),
        "high_audio": sum(1 for _, t in evaluated if t["is_high_audio"]),
    }

    if telemetry_count == 0:
        return _unavailable_payload(quick_filter_counts)

    # 1. Newcomer breakout rate (Lv.1~Lv.3 or <=2 books, non-matrix)
    known_author_books = [
        t for _, t in evaluated if t["author_level"] is not None or t["author_book_count"] is not None
    ]
    newcomer_count = quick_filter_counts["newcomer"]
    newcomer_denom = len(known_author_books) if known_author_books else telemetry_count
    newcomer_breakout_rate = (
        round(newcomer_count / newcomer_denom, 4) if newcomer_denom > 0 else None
    )

    # 2. Cold-start group distribution
    cs_counts: dict[str, tuple[str, int]] = {}
    known_cs_total = 0
    mainstream_pool_count = quick_filter_counts["mainstream_pool"]
    legacy_pool_count = 0
    for _, t in evaluated:
        code = t.get("cold_start_group_code")
        label = t.get("cold_start_group")
        if not code and not label:
            continue
        known_cs_total += 1
        key = str(code or label)
        disp = str(label or COLD_START_GROUP_ENUM.get(key, key))
        prev_disp, prev_cnt = cs_counts.get(key, (disp, 0))
        cs_counts[key] = (prev_disp, prev_cnt + 1)
        if code in LEGACY_COLD_START_CODES:
            legacy_pool_count += 1

    mainstream_pool_rate = (
        round(mainstream_pool_count / known_cs_total, 4) if known_cs_total > 0 else None
    )
    cold_start_distribution = [
        {
            "code": code,
            "label": label,
            "count": count,
            "share": round(count / known_cs_total, 4) if known_cs_total > 0 else 0.0,
        }
        for code, (label, count) in sorted(cs_counts.items(), key=lambda item: (-item[1][1], item[0]))
    ]

    # 3. Medians, conversion & audio penetration
    reads_14d = [t["read_count_14d"] for _, t in evaluated if t["read_count_14d"] is not None]
    shelfs_14d = [t["shelf_count_14d"] for _, t in evaluated if t["shelf_count_14d"] is not None]
    conv_rates = [t["read_to_shelf_rate"] for _, t in evaluated if t["read_to_shelf_rate"] is not None]
    listen_ratios = [t["listen_ratio"] for _, t in evaluated if t["listen_ratio"] is not None]

    median_read_14d = int(round(statistics.median(reads_14d))) if reads_14d else None
    median_shelf_14d = int(round(statistics.median(shelfs_14d))) if shelfs_14d else None
    median_read_to_shelf_rate = round(float(statistics.median(conv_rates)), 4) if conv_rates else None
    avg_read_to_shelf_rate = round(float(sum(conv_rates) / len(conv_rates)), 4) if conv_rates else None

    sum_listen = 0
    sum_read_for_listen = 0
    for _, t in evaluated:
        if t["listen_count_14d"] is not None and t["read_count_14d"] is not None and t["read_count_14d"] > 0:
            sum_listen += t["listen_count_14d"]
            sum_read_for_listen += t["read_count_14d"]
        elif t["listen_count_30d"] is not None and t["read_count_30d"] is not None and t["read_count_30d"] > 0:
            sum_listen += t["listen_count_30d"]
            sum_read_for_listen += t["read_count_30d"]

    if sum_read_for_listen > 0:
        audio_penetration_rate = round(_clamp(sum_listen / sum_read_for_listen, 0.0, _RATIO_CAP), 4)
    elif listen_ratios:
        audio_penetration_rate = round(float(statistics.median(listen_ratios)), 4)
    else:
        audio_penetration_rate = None

    high_audio_count = quick_filter_counts["high_audio"]

    # 4. Front-row congestion & traffic light
    ordered_by_rank = sorted(
        evaluated,
        key=lambda pair: (
            pair[0].get("rank")
            if isinstance(pair[0].get("rank"), int) and not isinstance(pair[0].get("rank"), bool) and pair[0]["rank"] > 0
            else 999999
        ),
    )
    front_slice = ordered_by_rank[: min(15, len(ordered_by_rank))]
    front_legacy_cnt = sum(
        1
        for _, t in front_slice
        if t["archetype"] in ("W", "W-Matrix") or t.get("cold_start_group_code") in LEGACY_COLD_START_CODES
    )
    front_legacy_share = (front_legacy_cnt / len(front_slice)) if front_slice else 0.0
    gini_read = _gini([float(v) for v in reads_14d]) if len(reads_14d) >= 3 else 0.0

    if (
        (mainstream_pool_rate is not None and mainstream_pool_rate < 0.42)
        or front_legacy_share >= 0.55
        or (newcomer_breakout_rate is not None and len(known_author_books) >= 5 and newcomer_breakout_rate < 0.14)
    ):
        traffic_light = {
            "level": "red",
            "label": "红灯 · 老书与高阶盘拥挤",
            "summary": "前排存量老书或高等级作者占比较高，新号正面同质化竞争成本偏高，宜走细分错位设定。",
        }
    elif (
        (mainstream_pool_rate is None or mainstream_pool_rate >= 0.65)
        and (newcomer_breakout_rate is not None and newcomer_breakout_rate >= 0.28)
        and front_legacy_share < 0.42
        and gini_read < 0.55
    ):
        traffic_light = {
            "level": "green",
            "label": "绿灯 · 新人突围窗口敞开",
            "summary": "主流冷启动流量池占比高，低等级或少书作者上榜活跃，适合新书聚焦核心卖点切入。",
        }
    else:
        traffic_light = {
            "level": "amber",
            "label": "黄灯 · 新老同台竞速",
            "summary": "主流冷启动池仍有晋级席位，但头部流量较集中，需靠前三章强留存与读架转化突围。",
        }

    # 5. Dark horses & risk alerts
    dark_horse_count = quick_filter_counts["dark_horse"]
    dh_candidates = [
        (b, t)
        for b, t in evaluated
        if t["is_dark_horse"]
    ]
    if len(dh_candidates) < 3:
        existing_dh = {str(b.get("id")) for b, _ in dh_candidates}
        fallback_dh = [
            (b, t)
            for b, t in evaluated
            if str(b.get("id")) not in existing_dh
            and t["dhrs_score"] is not None
            and t["dhrs_score"] >= 55.0
            and t["archetype"] not in ("W", "W-Matrix", "R")
        ]
        fallback_dh.sort(
            key=lambda pair: (
                -(pair[1]["dhrs_score"] or 0.0),
                -(pair[1]["read_to_shelf_rate"] or 0.0),
                pair[0].get("rank") or 999999,
            )
        )
        dh_candidates.extend(fallback_dh[: 3 - len(dh_candidates)])

    dh_candidates.sort(
        key=lambda pair: (
            0 if pair[1]["is_dark_horse"] else 1,
            -(pair[1]["dhrs_score"] or 0.0),
            -(pair[1]["read_to_shelf_rate"] or 0.0),
            pair[0].get("rank") or 999999,
        )
    )
    top_dark_horses = [
        {
            "book_id": str(b.get("id") or ""),
            "title": str(b.get("title") or ""),
            "author": str(b.get("author") or ""),
            "rank": b.get("rank") if isinstance(b.get("rank"), int) and not isinstance(b.get("rank"), bool) else None,
            "dhrs_score": t["dhrs_score"],
            "author_level": t["author_level"],
            "author_book_count": t["author_book_count"],
            "read_count_14d": t["read_count_14d"],
            "shelf_count_14d": t["shelf_count_14d"],
            "read_to_shelf_rate": t["read_to_shelf_rate"],
        }
        for b, t in dh_candidates[:5]
    ]

    risk_books_count = sum(
        1
        for _, t in evaluated
        if t["archetype"] == "R" or t.get("cold_start_audit_code") == "2" or t.get("risk_level_code") in ("5", "6")
    )

    # 6. 2–4 Plain-Chinese Actionable Opening-Book Strategy Recommendations
    recommendations: list[str] = []
    board_name = _clean_str(snapshot.get("category"), 40) or _clean_str(snapshot.get("board"), 40) or "当前榜单"

    # Recommendation 1: Cold-start pool & newcomer entry strategy
    if traffic_light["level"] == "green":
        nb_pct = f"{(newcomer_breakout_rate or 0) * 100:.1f}%"
        mp_txt = f"，主流冷启动池占比 {mainstream_pool_rate * 100:.1f}%" if mainstream_pool_rate is not None else ""
        recommendations.append(
            f"【切入判断】{board_name}新人突围率达 {nb_pct}{mp_txt}，新号与前两本书作者友好度高，可按当前主流冷启动节奏直接开书试水。"
        )
    elif traffic_light["level"] == "red":
        leg_txt = f"存量老书池占 {legacy_pool_count} 本，" if legacy_pool_count > 0 else ""
        nb_txt = f"新人占比仅 {newcomer_breakout_rate * 100:.1f}%，" if newcomer_breakout_rate is not None else ""
        recommendations.append(
            f"【避坑提醒】{board_name}前排{leg_txt}{nb_txt}切忌盲目照搬百万字老书慢热开局；建议筛选「潜力黑马」观察近 14 天轻体量突围书的设定切口。"
        )
    else:
        nb_txt = f"新人突围率 {newcomer_breakout_rate * 100:.1f}%" if newcomer_breakout_rate is not None else "新老作品同场竞争"
        mp_txt = f"主流冷启动池占 {mainstream_pool_rate * 100:.1f}%" if mainstream_pool_rate is not None else "流量按赛马阶梯分发"
        recommendations.append(
            f"【赛道水位】{board_name}{nb_txt}、{mp_txt}，晋级通道正常开放，开书需在书名简介第一眼立住差异化人设或反差冲突。"
        )

    # Recommendation 2: 14d read & read-to-shelf conversion benchmark
    if median_read_14d is not None or avg_read_to_shelf_rate is not None:
        r14_txt = f"14 天在读中位数 {_fmt_cn_count(median_read_14d)}" if median_read_14d is not None else "样本在读分层明显"
        if avg_read_to_shelf_rate is not None:
            conv_pct = avg_read_to_shelf_rate * 100
            if conv_pct >= 20.0:
                hook_advice = "榜单整体加书架粘性强，前三章务必给出清晰主线预期与章末追读钩子，避免文不对题导致掉架。"
            else:
                hook_advice = "部分上榜书存在高点击低加架分化，只要冷启动期稳住 18% 以上读架转化率即可建立晋级优势。"
            recommendations.append(f"【留存基准】{r14_txt}，平均读架转化率 {conv_pct:.1f}%；{hook_advice}")
        else:
            recommendations.append(f"【热度基准】{r14_txt}，建议优先对比同字数段作品的 14 天书架增量评估测试期留存。")

    # Recommendation 3: Audio penetration & narrative style
    if audio_penetration_rate is not None:
        aud_pct = audio_penetration_rate * 100
        if aud_pct >= 28.0:
            recommendations.append(
                f"【听书红利】赛道听书渗透率达 {aud_pct:.1f}%（高听书盘 {high_audio_count} 本），行文宜保持对话指代清晰、少用复杂视觉长表，兼顾通勤听书完读收益。"
            )
        else:
            recommendations.append(
                f"【阅读节奏】当前以视觉快读为主（听书渗透率 {aud_pct:.1f}%），宜压缩无效铺垫、加快前五章事件推进密度与爽点兑现。"
            )

    # Recommendation 4: Specific dark-horse拆书 anchor or governance risk caution (capped at 4 items)
    if top_dark_horses and dark_horse_count > 0:
        top_dh = top_dark_horses[0]
        rank_prefix = f"原榜 #{top_dh['rank']} " if top_dh.get("rank") else ""
        lvl_note = f"（{top_dh['author_level']}）" if top_dh.get("author_level") else ""
        recommendations.append(
            f"【拆书靶标】可重点研究{rank_prefix}《{top_dh['title']}》{lvl_note}（黑马指数 {top_dh['dhrs_score']}），拆解其开篇前三章切入方式；筛选仅作参考，不代表保证爆款。"
        )
    elif risk_books_count >= 2:
        recommendations.append(
            f"【风控观察】榜内有 {risk_books_count} 本作品处于静默未放量或限流观察状态，开书选题应避开擦边敏感词与同质化套壳书名。"
        )

    return {
        "available": True,
        "sample_count": sample_count,
        "telemetry_count": telemetry_count,
        "traffic_light": traffic_light,
        "newcomer_breakout_rate": newcomer_breakout_rate,
        "newcomer_count": newcomer_count,
        "dark_horse_count": dark_horse_count,
        "top_dark_horses": top_dark_horses,
        "median_read_14d": median_read_14d,
        "median_shelf_14d": median_shelf_14d,
        "median_read_to_shelf_rate": median_read_to_shelf_rate,
        "avg_read_to_shelf_rate": avg_read_to_shelf_rate,
        "audio_penetration_rate": audio_penetration_rate,
        "high_audio_count": high_audio_count,
        "mainstream_pool_count": mainstream_pool_count,
        "mainstream_pool_rate": mainstream_pool_rate,
        "cold_start_distribution": cold_start_distribution,
        "recommendations": recommendations[:4],
        "quick_filter_counts": quick_filter_counts,
    }
