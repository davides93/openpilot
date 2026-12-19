#include "tools/imgui_common/texture.h"

#include <GLFW/glfw3.h>
#include "imgui_impl_opengl3_loader.h"

#include "tools/imgui_common/runtime.h"

namespace imgui_common {

namespace {

constexpr GLenum GL_LINEAR_MIPMAP_LINEAR_ = 0x2703;

// glGenerateMipmap is not part of the imgui GL loader
void generateMipmap() {
  static auto fn = (void (*)(GLenum))glfwGetProcAddress("glGenerateMipmap");
  if (fn != nullptr) fn(GL_TEXTURE_2D);
}

}  // namespace

void GlRgbaTexture::upload(int width, int height, const uint8_t *rgba) {
  if (width <= 0 || height <= 0 || rgba == nullptr) return;
  if (id_ == 0) {
    glGenTextures(1, &id_);
    glBindTexture(GL_TEXTURE_2D, id_);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, mipmap_ ? GL_LINEAR_MIPMAP_LINEAR_ : GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
  } else {
    glBindTexture(GL_TEXTURE_2D, id_);
  }
  glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
  glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
  if (width_ != width || height_ != height) {
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, width, height, 0, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
    width_ = width;
    height_ = height;
  } else {
    glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, width_, height_, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
  }
  if (mipmap_) generateMipmap();
  glBindTexture(GL_TEXTURE_2D, 0);
}

void GlRgbaTexture::destroy() {
  if (id_ != 0 && GlfwRuntime::isAlive() && glfwGetCurrentContext() != nullptr) {
    glDeleteTextures(1, &id_);
  }
  id_ = 0;
  width_ = 0;
  height_ = 0;
}

}  // namespace imgui_common
