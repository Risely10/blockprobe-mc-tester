#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace blockprobe {

enum class FrameStatus {
    Valid,
    Incomplete,
    MalformedVarInt,
    OversizedFrame
};

struct VarIntDecodeResult {
    bool ok = false;
    bool incomplete = false;
    int32_t value = 0;
    size_t bytes_read = 0;
};

struct FrameCheckResult {
    FrameStatus status = FrameStatus::Incomplete;
    int32_t payload_length = 0;
    size_t header_bytes = 0;
    size_t total_frame_bytes = 0;
};

std::vector<uint8_t> encode_varint(int32_t value);
VarIntDecodeResult decode_varint(const uint8_t* data, size_t len);
FrameCheckResult inspect_frame(const uint8_t* data, size_t len, int32_t max_frame_bytes);

}  // namespace blockprobe
