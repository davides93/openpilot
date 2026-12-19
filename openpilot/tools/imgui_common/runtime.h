#pragma once

#include <GLFW/glfw3.h>

namespace imgui_common {

struct GlfwConfig {
  const char *title = "";
  int width = 1280;
  int height = 720;
  bool visible = true;
  bool resizable = true;
  int swap_interval = 1;
  GLFWerrorfun error_callback = nullptr;
};

class GlfwRuntime {
public:
  explicit GlfwRuntime(const GlfwConfig &config);
  ~GlfwRuntime();

  GlfwRuntime(const GlfwRuntime &) = delete;
  GlfwRuntime &operator=(const GlfwRuntime &) = delete;

  GLFWwindow *window() const { return window_; }
  static bool isAlive();

private:
  GLFWwindow *window_ = nullptr;
};

struct ImGuiConfig {
  bool docking = true;
  bool viewports = false;
  bool viewports_no_decoration = false;
  bool docking_transparent_payload = false;
  GLFWkeyfun key_callback = nullptr;
};

class ImGuiRuntime {
public:
  explicit ImGuiRuntime(GLFWwindow *window, const ImGuiConfig &config = {});
  ~ImGuiRuntime();

  ImGuiRuntime(const ImGuiRuntime &) = delete;
  ImGuiRuntime &operator=(const ImGuiRuntime &) = delete;
};

}  // namespace imgui_common
