#include "tools/imgui_common/jpeg.h"

#include <algorithm>
#include <cmath>
#include <cstdint>

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavutil/pixfmt.h>
}

namespace imgui_common {

bool decodeJpegToRgba(const uint8_t *data, size_t size, int *width, int *height, std::vector<uint8_t> *rgba) {
  if (data == nullptr || size == 0 || size > static_cast<size_t>(INT32_MAX) ||
      width == nullptr || height == nullptr || rgba == nullptr) {
    return false;
  }

  const AVCodec *codec = avcodec_find_decoder(AV_CODEC_ID_MJPEG);
  AVCodecContext *context = codec != nullptr ? avcodec_alloc_context3(codec) : nullptr;
  AVFrame *frame = av_frame_alloc();
  AVPacket *packet = av_packet_alloc();
  bool ok = false;
  if (context != nullptr && frame != nullptr && packet != nullptr && av_new_packet(packet, static_cast<int>(size)) >= 0) {
    std::copy(data, data + size, packet->data);
    ok = avcodec_open2(context, codec, nullptr) >= 0 &&
         avcodec_send_packet(context, packet) >= 0 &&
         avcodec_receive_frame(context, frame) >= 0 &&
         frame->width > 0 && frame->height > 0;
  }

  int chroma_x_shift = 0;
  int chroma_y_shift = 0;
  if (ok) {
    switch (static_cast<AVPixelFormat>(frame->format)) {
      case AV_PIX_FMT_YUV420P:
      case AV_PIX_FMT_YUVJ420P:
        chroma_x_shift = 1;
        chroma_y_shift = 1;
        break;
      case AV_PIX_FMT_YUV422P:
      case AV_PIX_FMT_YUVJ422P:
        chroma_x_shift = 1;
        break;
      case AV_PIX_FMT_YUV444P:
      case AV_PIX_FMT_YUVJ444P:
        break;
      default:
        ok = false;
        break;
    }
  }

  if (ok) {
    *width = frame->width;
    *height = frame->height;
    rgba->resize(static_cast<size_t>(frame->width) * static_cast<size_t>(frame->height) * 4U);
    const bool full_range = frame->color_range == AVCOL_RANGE_JPEG ||
                            frame->format == AV_PIX_FMT_YUVJ420P ||
                            frame->format == AV_PIX_FMT_YUVJ422P ||
                            frame->format == AV_PIX_FMT_YUVJ444P;
    const float y_scale = full_range ? 1.0f : 1.164383f;
    const float y_offset = full_range ? 0.0f : 16.0f;
    const float kr = full_range ? 1.402f : 1.596027f;
    const float kgu = full_range ? 0.344136f : 0.391762f;
    const float kgv = full_range ? 0.714136f : 0.812968f;
    const float kb = full_range ? 1.772f : 2.017232f;
    for (int y = 0; y < frame->height; ++y) {
      const uint8_t *y_row = frame->data[0] + y * frame->linesize[0];
      const uint8_t *u_row = frame->data[1] + (y >> chroma_y_shift) * frame->linesize[1];
      const uint8_t *v_row = frame->data[2] + (y >> chroma_y_shift) * frame->linesize[2];
      uint8_t *dst = rgba->data() + static_cast<size_t>(y) * static_cast<size_t>(frame->width) * 4U;
      for (int x = 0; x < frame->width; ++x) {
        const float luma = y_scale * (static_cast<float>(y_row[x]) - y_offset);
        const float u = static_cast<float>(u_row[x >> chroma_x_shift]) - 128.0f;
        const float v = static_cast<float>(v_row[x >> chroma_x_shift]) - 128.0f;
        const float r = luma + kr * v;
        const float g = luma - kgu * u - kgv * v;
        const float b = luma + kb * u;
        dst[x * 4 + 0] = static_cast<uint8_t>(std::clamp(std::lround(r), 0L, 255L));
        dst[x * 4 + 1] = static_cast<uint8_t>(std::clamp(std::lround(g), 0L, 255L));
        dst[x * 4 + 2] = static_cast<uint8_t>(std::clamp(std::lround(b), 0L, 255L));
        dst[x * 4 + 3] = 255;
      }
    }
  }

  av_packet_free(&packet);
  av_frame_free(&frame);
  avcodec_free_context(&context);
  return ok;
}

}  // namespace imgui_common
