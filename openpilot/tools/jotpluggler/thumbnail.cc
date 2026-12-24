#include "tools/jotpluggler/thumbnail.h"

#include "tools/imgui_common/jpeg.h"
#include "tools/imgui_common/texture.h"

#include <algorithm>
#include <cmath>

namespace {

std::string format_thumbnail_time(double seconds) {
  const int rounded = std::max(0, static_cast<int>(std::lround(seconds)));
  const int hours = rounded / 3600;
  const int minutes = (rounded % 3600) / 60;
  const int secs = rounded % 60;
  if (hours > 0) {
    return util::string_format("%d:%02d:%02d", hours, minutes, secs);
  }
  return util::string_format("%02d:%02d", minutes, secs);
}

}  // namespace

struct ThumbnailView::Impl {
  ~Impl() {
    destroy_texture();
  }

  void setThumbnails(const std::vector<ThumbnailFrame> &next_thumbnails) {
    destroy_texture();
    thumbnails = &next_thumbnails;
    displayed_index = -1;
    failed_index = -1;
  }

  void update(double tracker_time) {
    if (thumbnails == nullptr || thumbnails->empty()) return;
    auto it = std::lower_bound(thumbnails->begin(), thumbnails->end(), tracker_time,
                               [](const ThumbnailFrame &frame, double time) {
                                 return frame.timestamp < time;
                               });
    if (it == thumbnails->end()) {
      it = std::prev(thumbnails->end());
    } else if (it != thumbnails->begin()) {
      const auto previous = std::prev(it);
      if (std::abs(previous->timestamp - tracker_time) <= std::abs(it->timestamp - tracker_time)) {
        it = previous;
      }
    }
    const int index = static_cast<int>(std::distance(thumbnails->begin(), it));
    if (index == displayed_index || index == failed_index) return;

    int width = 0;
    int height = 0;
    std::vector<uint8_t> rgba;
    if (!imgui_common::decodeJpegToRgba(it->jpeg.data(), it->jpeg.size(), &width, &height, &rgba)) {
      failed_index = index;
      return;
    }

    texture.upload(width, height, rgba.data());
    displayed_index = index;
    failed_index = -1;
  }

  void drawSized(ImVec2 size, bool loading) const {
    size.x = std::max(1.0f, size.x);
    size.y = std::max(1.0f, size.y);
    ImGui::InvisibleButton("##thumbnail_sized", size);
    const ImVec2 pane_min = ImGui::GetItemRectMin();
    const ImVec2 pane_max = ImGui::GetItemRectMax();
    ImDrawList *draw_list = ImGui::GetWindowDrawList();
    draw_list->AddRectFilled(pane_min, pane_max, IM_COL32(24, 24, 24, 255));

    if (texture.valid()) {
      const float scale = std::min(size.x / static_cast<float>(texture.width()),
                                   size.y / static_cast<float>(texture.height()));
      const ImVec2 image_size(static_cast<float>(texture.width()) * scale,
                              static_cast<float>(texture.height()) * scale);
      const ImVec2 image_min(pane_min.x + (size.x - image_size.x) * 0.5f,
                             pane_min.y + (size.y - image_size.y) * 0.5f);
      const ImVec2 image_max(image_min.x + image_size.x, image_min.y + image_size.y);
      draw_list->AddImage(texture.textureId(), image_min, image_max);

      if (thumbnails != nullptr && displayed_index >= 0
          && displayed_index < static_cast<int>(thumbnails->size())) {
        const ThumbnailFrame &frame = (*thumbnails)[static_cast<size_t>(displayed_index)];
        const std::string label = util::string_format("%s  ·  segment %d  ·  %d/%zu",
                                                      format_thumbnail_time(frame.timestamp).c_str(),
                                                      frame.segment,
                                                      displayed_index + 1,
                                                      thumbnails->size());
        const ImVec2 text_size = ImGui::CalcTextSize(label.c_str());
        const ImVec2 label_min(image_min.x, std::max(image_min.y, image_max.y - text_size.y - 14.0f));
        draw_list->AddRectFilled(label_min, image_max, IM_COL32(0, 0, 0, 175));
        draw_list->AddText(ImVec2(label_min.x + 7.0f, label_min.y + 7.0f), IM_COL32_WHITE, label.c_str());
      }
      return;
    }

    const bool has_thumbnails = thumbnails != nullptr && !thumbnails->empty();
    const char *label = loading ? "loading" : (has_thumbnails ? "invalid thumbnail" : "no thumbnails");
    const ImVec2 text_size = ImGui::CalcTextSize(label);
    draw_list->AddText(ImVec2(pane_min.x + (size.x - text_size.x) * 0.5f,
                              pane_min.y + (size.y - text_size.y) * 0.5f),
                       IM_COL32(187, 187, 187, 255), label);
  }

  void destroy_texture() {
    texture.destroy();
  }

  const std::vector<ThumbnailFrame> *thumbnails = nullptr;
  int displayed_index = -1;
  int failed_index = -1;
  imgui_common::GlRgbaTexture texture;
};

ThumbnailView::ThumbnailView() : impl_(std::make_unique<Impl>()) {}
ThumbnailView::~ThumbnailView() = default;

void ThumbnailView::setThumbnails(const std::vector<ThumbnailFrame> &thumbnails) {
  impl_->setThumbnails(thumbnails);
}

void ThumbnailView::update(double tracker_time) {
  impl_->update(tracker_time);
}

void ThumbnailView::drawSized(ImVec2 size, bool loading) {
  impl_->drawSized(size, loading);
}

void draw_thumbnail_pane(AppSession *session, UiState *state) {
  if (session->thumbnail_view == nullptr) {
    ImGui::TextDisabled("Thumbnails unavailable");
    return;
  }
  if (state->has_tracker_time) {
    session->thumbnail_view->update(state->tracker_time);
  }
  session->thumbnail_view->drawSized(ImGui::GetContentRegionAvail(), session->async_route_loading);
}
