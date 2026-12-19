#include "tools/imgui_common/runtime.h"

#include <atomic>
#include <cstdio>
#include <stdexcept>

#include "imgui.h"
#include "imgui_impl_glfw.h"
#include "imgui_impl_opengl3.h"
#include "implot.h"

namespace imgui_common {

namespace {

std::atomic<bool> g_glfw_alive{false};

void defaultGlfwErrorCallback(int error, const char *description) {
  fprintf(stderr, "GLFW error %d: %s\n", error, description != nullptr ? description : "unknown");
}

}  // namespace

GlfwRuntime::GlfwRuntime(const GlfwConfig &config) {
  glfwSetErrorCallback(config.error_callback != nullptr ? config.error_callback : defaultGlfwErrorCallback);
  if (!glfwInit()) throw std::runtime_error("glfwInit failed");
  g_glfw_alive.store(true);

  glfwWindowHint(GLFW_CONTEXT_VERSION_MAJOR, 3);
  glfwWindowHint(GLFW_CONTEXT_VERSION_MINOR, 3);
  glfwWindowHint(GLFW_OPENGL_PROFILE, GLFW_OPENGL_CORE_PROFILE);
#ifdef __APPLE__
  glfwWindowHint(GLFW_OPENGL_FORWARD_COMPAT, GLFW_TRUE);
#endif
  glfwWindowHint(GLFW_RESIZABLE, config.resizable ? GLFW_TRUE : GLFW_FALSE);
  glfwWindowHint(GLFW_VISIBLE, config.visible ? GLFW_TRUE : GLFW_FALSE);

  window_ = glfwCreateWindow(config.width, config.height, config.title, nullptr, nullptr);
  if (window_ == nullptr) {
    g_glfw_alive.store(false);
    glfwTerminate();
    throw std::runtime_error("glfwCreateWindow failed");
  }

  if (!config.resizable) {
    glfwSetWindowSizeLimits(window_, config.width, config.height, config.width, config.height);
  }
  glfwMakeContextCurrent(window_);
  glfwSwapInterval(config.swap_interval);
}

GlfwRuntime::~GlfwRuntime() {
  if (window_ != nullptr) {
    glfwDestroyWindow(window_);
  }
  g_glfw_alive.store(false);
  glfwTerminate();
}

bool GlfwRuntime::isAlive() {
  return g_glfw_alive.load();
}

ImGuiRuntime::ImGuiRuntime(GLFWwindow *window, const ImGuiConfig &config) {
  IMGUI_CHECKVERSION();
  ImGui::CreateContext();
  ImPlot::CreateContext();

  ImGuiIO &io = ImGui::GetIO();
  if (config.docking) io.ConfigFlags |= ImGuiConfigFlags_DockingEnable;
  if (config.viewports) io.ConfigFlags |= ImGuiConfigFlags_ViewportsEnable;
  io.ConfigViewportsNoDecoration = config.viewports_no_decoration;
  io.ConfigDockingTransparentPayload = config.docking_transparent_payload;
  io.IniFilename = nullptr;
  io.LogFilename = nullptr;

  if (!ImGui_ImplGlfw_InitForOpenGL(window, true)) {
    ImPlot::DestroyContext();
    ImGui::DestroyContext();
    throw std::runtime_error("ImGui_ImplGlfw_InitForOpenGL failed");
  }
  if (config.key_callback != nullptr) {
    glfwSetKeyCallback(window, config.key_callback);
  }
  if (!ImGui_ImplOpenGL3_Init("#version 330")) {
    ImGui_ImplGlfw_Shutdown();
    ImPlot::DestroyContext();
    ImGui::DestroyContext();
    throw std::runtime_error("ImGui_ImplOpenGL3_Init failed");
  }
}

ImGuiRuntime::~ImGuiRuntime() {
  ImGui_ImplOpenGL3_Shutdown();
  ImGui_ImplGlfw_Shutdown();
  ImPlot::DestroyContext();
  ImGui::DestroyContext();
}

}  // namespace imgui_common
