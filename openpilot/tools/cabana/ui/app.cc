#include "tools/cabana/ui/app.h"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <stdexcept>
#include <thread>
#include <utility>

#include "imgui.h"
#include "imgui_internal.h"
#include "imgui_impl_glfw.h"
#include "imgui_impl_opengl3.h"
#include "imgui_impl_opengl3_loader.h"
#include <GLFW/glfw3.h>

#include "tools/cabana/settings.h"
#include "tools/cabana/ui/inistate.h"
#include "tools/cabana/ui/util.h"
#include "tools/cabana/ui/mainwin.h"
#include "tools/cabana/utils/util.h"
#include "tools/imgui_common/runtime.h"

namespace {

std::atomic<bool> g_signal_exit{false};
std::vector<KeyEvent> g_key_events;
void keyCallback(GLFWwindow *window, int key, int scancode, int action, int mods) {
  ImGui_ImplGlfw_KeyCallback(window, key, scancode, action, mods);
  if (action == GLFW_PRESS) g_key_events.push_back({key, mods});
}

void hookViewportCallbacks() {
  for (ImGuiViewport *viewport : ImGui::GetPlatformIO().Viewports) {
    if (viewport->PlatformHandle == nullptr || viewport == ImGui::GetMainViewport()) continue;
    glfwSetKeyCallback((GLFWwindow *)viewport->PlatformHandle, keyCallback);
  }
}

// Dialogs float out into their own OS windows, so clicking another cabana window would raise it over
// the modals. Re-raise the whole modal stack, bottom to top, like native modal dialogs.
void keepModalsInFront() {
  ImGuiContext &g = *GImGui;
  ImGuiWindow *top_modal = ImGui::GetTopMostPopupModal();
  if (top_modal == nullptr) return;

  // the top-most modal and any popups above it (combos, menus) may hold focus
  int top_idx = -1;
  for (int i = 0; i < g.OpenPopupStack.Size; ++i) {
    if (g.OpenPopupStack[i].Window == top_modal) top_idx = i;
  }
  if (top_idx < 0) return;
  auto allowed = [&](ImGuiWindow *w) {
    for (int i = top_idx; i < g.OpenPopupStack.Size; ++i) {
      if (g.OpenPopupStack[i].Window == w) return true;
    }
    return false;
  };

  bool stolen = false;
  for (ImGuiViewport *viewport : ImGui::GetPlatformIO().Viewports) {
    GLFWwindow *w = (GLFWwindow *)viewport->PlatformHandle;
    if (w == nullptr || !glfwGetWindowAttrib(w, GLFW_FOCUSED)) continue;
    if (!allowed(static_cast<ImGuiViewportP *>(viewport)->Window)) stolen = true;
    break;
  }
  if (!stolen) return;

  for (int i = 0; i <= top_idx; ++i) {
    ImGuiWindow *w = g.OpenPopupStack[i].Window;
    if (w == nullptr || !(w->Flags & ImGuiWindowFlags_Modal) || w->Viewport == nullptr) continue;
    if (w->Viewport->Window != w || w->Viewport->PlatformHandle == nullptr) continue;  // own OS window only
    glfwFocusWindow((GLFWwindow *)w->Viewport->PlatformHandle);
  }
}

void paceFrame() {
  using clock = std::chrono::steady_clock;
  static clock::duration period = [] {
    const GLFWvidmode *mode = glfwGetVideoMode(glfwGetPrimaryMonitor());
    int hz = (mode != nullptr && mode->refreshRate > 0) ? mode->refreshRate : 60;
    return std::chrono::duration_cast<clock::duration>(std::chrono::duration<double>(1.0 / hz));
  }();
  static clock::time_point next = clock::now();
  next += period;
  auto now = clock::now();
  if (next < now) {
    next = now;  // fell behind (slow frame or hidden window): don't try to catch up
    return;
  }
  std::this_thread::sleep_until(next);
}

void renderFrame(GLFWwindow *window, MainWindow *win) {
  glfwPollEvents();
  utils::drainMainThreadQueue();

  int fb_w = 0, fb_h = 0;
  glfwGetFramebufferSize(window, &fb_w, &fb_h);

  ImGui_ImplOpenGL3_NewFrame();
  ImGui_ImplGlfw_NewFrame();
  ImGui::NewFrame();
  win->draw();
  ImGui::Render();

  const ImVec4 &bg = ImGui::GetStyle().Colors[ImGuiCol_WindowBg];
  glViewport(0, 0, fb_w, fb_h);
  glClearColor(bg.x, bg.y, bg.z, 1.0f);
  glClear(GL_COLOR_BUFFER_BIT);
  ImGui_ImplOpenGL3_RenderDrawData(ImGui::GetDrawData());

  if (ImGui::GetIO().ConfigFlags & ImGuiConfigFlags_ViewportsEnable) {
    GLFWwindow *backup_context = glfwGetCurrentContext();
    ImGui::UpdatePlatformWindows();
    hookViewportCallbacks();
    keepModalsInFront();
    ImGui::RenderPlatformWindowsDefault();
    glfwMakeContextCurrent(backup_context);
  }
  glfwSwapBuffers(window);
  paceFrame();
}

}  // namespace

std::vector<KeyEvent> takeKeyEvents() {
  return std::exchange(g_key_events, {});
}

int run(std::unique_ptr<AbstractStream> stream, StreamLoader stream_loader, const std::string &dbc_file) {
  try {
    // SIGINT/SIGTERM close all windows (which may ask about unsaved changes), then exit
    UnixSignalHandler signal_handler([]() { g_signal_exit = true; });

#ifdef __APPLE__
    setMacAppName("Cabana");
#endif
    // Restore geometry and render the initial layout before mapping the window.
    imgui_common::GlfwRuntime glfw({
      .title = "Cabana",
      .width = 1600,
      .height = 900,
      .visible = false,
      .resizable = true,
      .swap_interval = 0,
    });
    imgui_common::ImGuiRuntime imgui(glfw.window(), {
      .docking = true,
      .viewports = true,
      .viewports_no_decoration = true,
      .docking_transparent_payload = true,
      .key_callback = keyCallback,
    });
    loadFonts();
    applyTheme(settings.theme);
    inistate::addSettingsHandler();
    inistate::load();
    inistate::applyWindowGeometry(glfw.window());

    MainWindow win(glfw.window(), std::move(stream), std::move(stream_loader), dbc_file);
    renderFrame(glfw.window(), &win);
    glfwShowWindow(glfw.window());
    while (!win.exited()) {
      if (g_signal_exit.exchange(false)) {
        printf("\nexiting...\n");
        win.close();
      } else if (glfwWindowShouldClose(glfw.window())) {
        glfwSetWindowShouldClose(glfw.window(), GLFW_FALSE);
        win.close();
      }
      renderFrame(glfw.window(), &win);
    }
    return 0;
  } catch (const std::exception &e) {
    fprintf(stderr, "%s\n", e.what());
    return 1;
  }
}
