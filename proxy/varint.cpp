#include "varint.hpp"

#include <limits>

namespace blockprobe {

std::vector<uint8_t> encode_varint(int32_t value) {
    std::vector<uint8_t> out;
    out.reserve(5);
    uint32_t uval = static_cast<uint32_t>(value);
    do {
        uint8_t byte = static_cast<uint8_t>(uval & 0x7Fu);
        uval >>= 7;
        if (uval != 0) {
            byte |= 0x80u;
        }
        out.push_back(byte);
    } while (uval != 0);
    return out;
}

VarIntDecodeResult decode_varint(const uint8_t* data, size_t len) {
    VarIntDecodeResult res;
    if (data == nullptr || len == 0) {
        res.incomplete = true;
        return res;
    }

    uint32_t result = 0;
    int shift = 0;
    for (size_t i = 0; i < len; ++i) {
        if (i >= 5) {
            // Minecraft protocol caps VarInts at 5 bytes (32-bit signed int).
            res.ok = false;
            res.incomplete = false;
            res.bytes_read = i;
            return res;
        }
        uint8_t current = data[i];
        // On the 5th byte, only the lower 4 bits are valid for a 32-bit integer,
        // and the continuation bit must be 0.
        if (i == 4 && (current & 0xF0u) != 0) {
            res.ok = false;
            res.incomplete = false;
            res.bytes_read = i + 1;
            return res;
        }

        result |= static_cast<uint32_t>(current & 0x7Fu) << shift;
        if ((current & 0x80u) == 0) {
            res.ok = true;
            res.incomplete = false;
            res.value = static_cast<int32_t>(result);
            res.bytes_read = i + 1;
            return res;
        }
        shift += 7;
    }

    res.ok = false;
    res.incomplete = true;
    res.bytes_read = len;
    return res;
}

FrameCheckResult inspect_frame(const uint8_t* data, size_t len, int32_t max_frame_bytes) {
    FrameCheckResult check;
    VarIntDecodeResult len_varint = decode_varint(data, len);
    if (len_varint.incomplete) {
        check.status = FrameStatus::Incomplete;
        return check;
    }
    if (!len_varint.ok || len_varint.value < 0) {
        check.status = FrameStatus::MalformedVarInt;
        check.header_bytes = len_varint.bytes_read;
        return check;
    }
    if (len_varint.value > max_frame_bytes) {
        check.status = FrameStatus::OversizedFrame;
        check.payload_length = len_varint.value;
        check.header_bytes = len_varint.bytes_read;
        return check;
    }

    size_t total = len_varint.bytes_read + static_cast<size_t>(len_varint.value);
    check.payload_length = len_varint.value;
    check.header_bytes = len_varint.bytes_read;
    check.total_frame_bytes = total;
    if (len < total) {
        check.status = FrameStatus::Incomplete;
        return check;
    }

    check.status = FrameStatus::Valid;
    return check;
}

}  // namespace blockprobe
