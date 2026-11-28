"""Unit and property-based tests for Minecraft protocol framing and fuzz generation."""

from __future__ import annotations

from hypothesis import given, strategies as st
import pytest

from probe.fuzzer import generate_fuzz_case
from probe.protocol import (
    DEFAULT_PROTOCOL_VERSION,
    PROTOCOL_1_21_4,
    PROTOCOL_26_2,
    VALID_WORKLOADS,
    BotLiveState,
    decode_string,
    decode_varint,
    encode_string,
    encode_varint,
    get_protocol_spec,
    offline_player_uuid,
    pack_packet,
    validate_workload,
)


@given(st.integers(min_value=-(2**31), max_value=2**31 - 1))
def test_varint_roundtrip_hypothesis(val: int) -> None:
    encoded = encode_varint(val)
    assert 1 <= len(encoded) <= 5
    decoded, next_pos = decode_varint(encoded, 0)
    assert decoded == val
    assert next_pos == len(encoded)


def test_overlong_varint_rejected() -> None:
    with pytest.raises(ValueError):
        decode_varint(bytes([0x80, 0x80, 0x80, 0x80, 0x80, 0x01]))


def test_string_roundtrip() -> None:
    raw = encode_string("BlockProbe_Bot_01")
    text, pos = decode_string(raw, 0)
    assert text == "BlockProbe_Bot_01"
    assert pos == len(raw)


def test_offline_uuid_deterministic() -> None:
    u1 = offline_player_uuid("bp_bot_001")
    u2 = offline_player_uuid("bp_bot_001")
    assert u1 == u2
    assert u1.version == 3


def test_pack_packet_uncompressed_and_compressed() -> None:
    uncomp = pack_packet(0x00, b"abc", compression_threshold=-1)
    frame_len, pos = decode_varint(uncomp, 0)
    assert frame_len == 4
    assert uncomp[pos:] == b"\x00abc"

    comp_small = pack_packet(0x00, b"abc", compression_threshold=256)
    _, p1 = decode_varint(comp_small, 0)
    uncomp_len, p2 = decode_varint(comp_small, p1)
    assert uncomp_len == 0
    assert comp_small[p2:] == b"\x00abc"

    comp_big = pack_packet(0x00, b"A" * 300, compression_threshold=64)
    _, bp1 = decode_varint(comp_big, 0)
    orig_len, _ = decode_varint(comp_big, bp1)
    assert orig_len == 301


@given(st.integers(min_value=0, max_value=10000), st.integers(min_value=0, max_value=100000))
def test_fuzz_generator_is_deterministic(idx: int, seed: int) -> None:
    c1 = generate_fuzz_case(idx, seed)
    c2 = generate_fuzz_case(idx, seed)
    assert c1 == c2
    assert len(c1.payload) > 0


def test_protocol_specs_default_to_26_2_and_keep_1_21_4() -> None:
    assert DEFAULT_PROTOCOL_VERSION == PROTOCOL_26_2 == 776
    spec_26_2 = get_protocol_spec(PROTOCOL_26_2)
    assert spec_26_2.version_name == "26.2"
    assert spec_26_2.play_s2c_keep_alive == 0x2C
    assert spec_26_2.play_c2s_keep_alive == 0x1C
    assert spec_26_2.play_s2c_position == 0x48
    assert spec_26_2.play_c2s_position == 0x1E
    assert spec_26_2.play_s2c_level_chunk_with_light == 0x2D
    assert spec_26_2.play_s2c_abilities == 0x40
    assert spec_26_2.play_c2s_abilities == 0x28

    spec_1_21_4 = get_protocol_spec(PROTOCOL_1_21_4)
    assert spec_1_21_4.version_name == "1.21.4"
    assert spec_1_21_4.play_s2c_keep_alive == 0x27

    with pytest.raises(ValueError):
        get_protocol_spec(999999)


def test_workload_validation_and_live_state_defaults() -> None:
    assert VALID_WORKLOADS == ("baseline", "explore")
    assert validate_workload("baseline") == "baseline"
    assert validate_workload("explore") == "explore"
    with pytest.raises(ValueError):
        validate_workload("invalid_mode")

    st = BotLiveState(username="bp_bot_001")
    assert st.entered_play is False
    assert st.in_play is False
    assert st.chunks_received == 0
