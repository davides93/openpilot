#include "tools/jotpluggler/app.h"
#include "tools/jotpluggler/common.h"
#include "tools/imgui_common/fonts.h"

void icon_add_font(float size, bool merge, const ImFont *base_font) {
  imgui_common::addBootstrapIconFont(size, base_font, merge);
}

bool icon_menu_item(const char *glyph, const char *label, const char *shortcut, bool selected, bool enabled) {
  assert(glyph != nullptr && glyph[0] != '\0');
  return ImGui::MenuItem(util::string_format("%s  %s", glyph, label).c_str(), shortcut, selected, enabled);
}
