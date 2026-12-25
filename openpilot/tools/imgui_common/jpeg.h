#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace imgui_common {

bool decodeJpegToRgba(const uint8_t *data, size_t size, int *width, int *height, std::vector<uint8_t> *rgba);

}  // namespace imgui_common
