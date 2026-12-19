#include "tools/imgui_common/fonts.h"

#include <cmath>

namespace imgui_common {

ImFont *addBootstrapIconFont(float size, const ImFont *base_font, bool merge) {
  ImFontConfig cfg;
  cfg.MergeMode = merge;
  cfg.GlyphMinAdvanceX = size;
  if (base_font != nullptr) {
    ImFontBaked *baked = const_cast<ImFont *>(base_font)->GetFontBaked(size);
    const float center = baked != nullptr ? (baked->Ascent + baked->Descent) * 0.5f : size * 0.5f;
    cfg.GlyphOffset.y = std::round(size * 0.5f - center);
  }
  static const ImWchar ranges[] = {0xF000, 0xF8FF, 0};
  return ImGui::GetIO().Fonts->AddFontFromFileTTF(BOOTSTRAP_ICONS_TTF, size, &cfg, ranges);
}

}  // namespace imgui_common
