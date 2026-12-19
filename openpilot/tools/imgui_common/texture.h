#pragma once

#include <cstdint>

#include "imgui.h"

namespace imgui_common {

class GlRgbaTexture {
public:
  GlRgbaTexture() = default;
  explicit GlRgbaTexture(bool mipmap) : mipmap_(mipmap) {}
  ~GlRgbaTexture() { destroy(); }

  GlRgbaTexture(const GlRgbaTexture &) = delete;
  GlRgbaTexture &operator=(const GlRgbaTexture &) = delete;

  void setMipmap(bool mipmap) { mipmap_ = mipmap; }
  void upload(int width, int height, const uint8_t *rgba);
  void destroy();

  unsigned int id() const { return id_; }
  int width() const { return width_; }
  int height() const { return height_; }
  bool valid() const { return id_ != 0 && width_ > 0 && height_ > 0; }
  ImTextureID textureId() const { return static_cast<ImTextureID>(static_cast<uintptr_t>(id_)); }
  ImTextureRef ref() const { return ImTextureRef(textureId()); }

private:
  unsigned int id_ = 0;
  int width_ = 0;
  int height_ = 0;
  bool mipmap_ = false;
};

}  // namespace imgui_common
