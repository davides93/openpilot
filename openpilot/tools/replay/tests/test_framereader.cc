#include <cstdint>
#include <cstring>
#include <memory>
#include <vector>

#include "common/tests/native_test.h"
#include "tools/replay/framereader.h"

#ifdef __APPLE__
#define TEST_HW_PIX_FMT AV_PIX_FMT_VIDEOTOOLBOX
#else
#define TEST_HW_PIX_FMT AV_PIX_FMT_CUDA
#endif

namespace {

struct AVFrameDeleter {
  void operator()(AVFrame *f) const { av_frame_free(&f); }
};
using AVFramePtr = std::unique_ptr<AVFrame, AVFrameDeleter>;

struct AVCodecParametersDeleter {
  void operator()(AVCodecParameters *p) const { avcodec_parameters_free(&p); }
};
using AVCodecParametersPtr = std::unique_ptr<AVCodecParameters, AVCodecParametersDeleter>;

struct TestVisionBuf {
  std::vector<uint8_t> storage;
  VisionBuf buf;

  TestVisionBuf(size_t w, size_t h, size_t stride, size_t uv_offset = 0, size_t total_len = 0) {
    if (uv_offset == 0) {
      uv_offset = stride * h;
    }
    if (total_len == 0) {
      total_len = uv_offset + stride * (h / 2);
    }
    storage.assign(total_len, 0xCC);
    buf.addr = storage.data();
    buf.len = total_len;
    buf.width = w;
    buf.height = h;
    buf.stride = stride;
    buf.uv_offset = uv_offset;
    buf.y = storage.data();
    buf.uv = storage.data() + uv_offset;
  }
};

class TestFFmpegVideoDecoder : public FFmpegVideoDecoder {
public:
  void setHwPixFmt(AVPixelFormat fmt) { hw_pix_fmt = fmt; }
};

AVFramePtr makeYuv420Frame(int w, int h, AVPixelFormat fmt,
                           std::vector<uint8_t> &y_plane,
                           std::vector<uint8_t> &u_plane,
                           std::vector<uint8_t> &v_plane) {
  y_plane.assign(static_cast<size_t>(w) * h, 0x11);
  u_plane.assign(static_cast<size_t>(w / 2) * (h / 2), 0x22);
  v_plane.assign(static_cast<size_t>(w / 2) * (h / 2), 0x33);

  AVFramePtr frame(av_frame_alloc());
  REQUIRE(frame != nullptr);
  frame->format = fmt;
  frame->width = w;
  frame->height = h;
  frame->data[0] = y_plane.data();
  frame->data[1] = u_plane.data();
  frame->data[2] = v_plane.data();
  frame->linesize[0] = w;
  frame->linesize[1] = w / 2;
  frame->linesize[2] = w / 2;
  return frame;
}

AVCodecParametersPtr makeH264Params(int w, int h) {
  AVCodecParametersPtr par(avcodec_parameters_alloc());
  REQUIRE(par != nullptr);
  par->codec_type = AVMEDIA_TYPE_VIDEO;
  par->codec_id = AV_CODEC_ID_H264;
  par->width = w;
  par->height = h;
  return par;
}

void test_open_validates_dimensions() {
  {
    FFmpegVideoDecoder dec;
    REQUIRE(!dec.open(nullptr, false));
  }

  const std::pair<int, int> invalid_dims[] = {
    {0, 0},
    {0, 64},
    {64, 0},
    {-64, 64},
    {64, -64},
    {63, 64},
    {64, 63},
    {1, 1},
    {16386, 64},
    {64, 16386},
  };
  for (const auto &[w, h] : invalid_dims) {
    FFmpegVideoDecoder dec;
    auto par = makeH264Params(w, h);
    REQUIRE(!dec.open(par.get(), false));
    REQUIRE(dec.width == 0);
    REQUIRE(dec.height == 0);
  }

  // Valid even dimensions (including non-multiple-of-4 width) must succeed without inflating width.
  {
    FFmpegVideoDecoder dec;
    auto par = makeH264Params(18, 16);
    REQUIRE(dec.open(par.get(), false));
    REQUIRE(dec.width == 18);
    REQUIRE(dec.height == 16);
  }
  {
    FFmpegVideoDecoder dec;
    auto par = makeH264Params(64, 64);
    REQUIRE(dec.open(par.get(), false));
    REQUIRE(dec.width == 64);
    REQUIRE(dec.height == 64);
  }
}

void test_copy_buffer_cpu_valid() {
  for (AVPixelFormat fmt : {AV_PIX_FMT_YUV420P, AV_PIX_FMT_YUVJ420P}) {
    TestFFmpegVideoDecoder dec;
    dec.width = 18;
    dec.height = 16;

    std::vector<uint8_t> y, u, v;
    auto frame = makeYuv420Frame(18, 16, fmt, y, u, v);
    TestVisionBuf dst(18, 16, 32);

    REQUIRE(dec.copyBuffer(frame.get(), &dst.buf));
    for (int row = 0; row < 16; ++row) {
      for (int col = 0; col < 18; ++col) {
        REQUIRE(dst.buf.y[row * dst.buf.stride + col] == 0x11);
      }
    }
    for (int row = 0; row < 8; ++row) {
      for (int col = 0; col < 9; ++col) {
        REQUIRE(dst.buf.uv[row * dst.buf.stride + 2 * col] == 0x22);
        REQUIRE(dst.buf.uv[row * dst.buf.stride + 2 * col + 1] == 0x33);
      }
    }
  }
}

void test_copy_buffer_rejects_midstream_shrink() {
  // Case 1: 64x64 stream decoding a shrunk 16x16 AV_PIX_FMT_YUV420P frame.
  TestFFmpegVideoDecoder dec;
  dec.width = 64;
  dec.height = 64;

  std::vector<uint8_t> y, u, v;
  auto frame = makeYuv420Frame(16, 16, AV_PIX_FMT_YUV420P, y, u, v);
  TestVisionBuf dst(64, 64, 64);

  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
}

void test_copy_buffer_rejects_non_yuv420p_and_null_planes() {
  // Case 2: 16x16 stream decoding an AV_PIX_FMT_GRAY8 frame with null U/V planes.
  TestFFmpegVideoDecoder dec;
  dec.width = 16;
  dec.height = 16;

  std::vector<uint8_t> y(16 * 16, 0x44);
  AVFramePtr frame(av_frame_alloc());
  REQUIRE(frame != nullptr);
  frame->format = AV_PIX_FMT_GRAY8;
  frame->width = 16;
  frame->height = 16;
  frame->data[0] = y.data();
  frame->data[1] = nullptr;
  frame->data[2] = nullptr;
  frame->linesize[0] = 16;
  frame->linesize[1] = 0;
  frame->linesize[2] = 0;

  TestVisionBuf dst(16, 16, 16);
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));

  // Even with AV_PIX_FMT_YUV420P, null plane pointers must be rejected.
  frame->format = AV_PIX_FMT_YUV420P;
  frame->linesize[1] = 8;
  frame->linesize[2] = 8;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));

  std::vector<uint8_t> u(8 * 8, 0x55), v(8 * 8, 0x66);
  frame->data[1] = u.data();
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));  // data[2] still null
  frame->data[2] = v.data();
  frame->data[0] = nullptr;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));  // data[0] null

  // NV12 on CPU path must be rejected.
  frame->data[0] = y.data();
  frame->format = AV_PIX_FMT_NV12;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
}

void test_copy_buffer_rejects_bad_linesizes() {
  TestFFmpegVideoDecoder dec;
  dec.width = 16;
  dec.height = 16;

  std::vector<uint8_t> y, u, v;
  TestVisionBuf dst(16, 16, 16);

  {
    auto frame = makeYuv420Frame(16, 16, AV_PIX_FMT_YUV420P, y, u, v);
    frame->linesize[0] = 15;
    REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  }
  {
    auto frame = makeYuv420Frame(16, 16, AV_PIX_FMT_YUV420P, y, u, v);
    frame->linesize[0] = -16;
    REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  }
  {
    auto frame = makeYuv420Frame(16, 16, AV_PIX_FMT_YUV420P, y, u, v);
    frame->linesize[1] = 7;
    REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  }
  {
    auto frame = makeYuv420Frame(16, 16, AV_PIX_FMT_YUV420P, y, u, v);
    frame->linesize[2] = -8;
    REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  }
}

void test_copy_buffer_rejects_undersized_visionbuf() {
  TestFFmpegVideoDecoder dec;
  dec.width = 32;
  dec.height = 32;

  std::vector<uint8_t> y, u, v;
  auto frame = makeYuv420Frame(32, 32, AV_PIX_FMT_YUV420P, y, u, v);

  // Null frame / null buf / null planes
  REQUIRE(!dec.copyBuffer(nullptr, nullptr));
  REQUIRE(!dec.copyBuffer(frame.get(), nullptr));

  TestVisionBuf valid_dst(32, 32, 32);
  {
    VisionBuf b = valid_dst.buf;
    b.y = nullptr;
    REQUIRE(!dec.copyBuffer(frame.get(), &b));
  }
  {
    VisionBuf b = valid_dst.buf;
    b.uv = nullptr;
    REQUIRE(!dec.copyBuffer(frame.get(), &b));
  }
  {
    // Stride smaller than width
    TestVisionBuf small_stride(32, 32, 16);
    REQUIRE(!dec.copyBuffer(frame.get(), &small_stride.buf));
  }
  {
    // VisionBuf width/height smaller than decoder dimensions
    TestVisionBuf small_dims(16, 32, 32);
    REQUIRE(!dec.copyBuffer(frame.get(), &small_dims.buf));
    TestVisionBuf small_h(32, 16, 32);
    REQUIRE(!dec.copyBuffer(frame.get(), &small_h.buf));
  }
  {
    // uv_offset overlaps Y plane
    TestVisionBuf bad_offset(32, 32, 32, 32 * 16, 32 * 48);
    REQUIRE(!dec.copyBuffer(frame.get(), &bad_offset.buf));
  }
  {
    // Total buffer length too small for UV plane
    TestVisionBuf short_len(32, 32, 32, 32 * 32, 32 * 32 + 32 * 8);
    REQUIRE(!dec.copyBuffer(frame.get(), &short_len.buf));
  }
}

void test_copy_buffer_hw_nv12() {
  TestFFmpegVideoDecoder dec;
  dec.width = 16;
  dec.height = 16;
  dec.setHwPixFmt(TEST_HW_PIX_FMT);

  std::vector<uint8_t> y(16 * 16, 0x77);
  std::vector<uint8_t> uv(16 * 8, 0x88);
  AVFramePtr frame(av_frame_alloc());
  REQUIRE(frame != nullptr);
  frame->format = AV_PIX_FMT_NV12;
  frame->width = 16;
  frame->height = 16;
  frame->data[0] = y.data();
  frame->data[1] = uv.data();
  frame->linesize[0] = 16;
  frame->linesize[1] = 16;

  TestVisionBuf dst(16, 16, 32);
  REQUIRE(dec.copyBuffer(frame.get(), &dst.buf));
  for (int row = 0; row < 16; ++row) {
    for (int col = 0; col < 16; ++col) {
      REQUIRE(dst.buf.y[row * dst.buf.stride + col] == 0x77);
    }
  }
  for (int row = 0; row < 8; ++row) {
    for (int col = 0; col < 16; ++col) {
      REQUIRE(dst.buf.uv[row * dst.buf.stride + col] == 0x88);
    }
  }

  // Wrong pixel format on HW path
  frame->format = AV_PIX_FMT_YUV420P;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  frame->format = AV_PIX_FMT_NV12;

  // Null UV plane on HW path
  frame->data[1] = nullptr;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  frame->data[1] = uv.data();

  // Short or negative linesize on HW path
  frame->linesize[1] = 12;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  frame->linesize[1] = -16;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
  frame->linesize[1] = 16;

  // Shrunk frame on HW path
  frame->width = 8;
  REQUIRE(!dec.copyBuffer(frame.get(), &dst.buf));
}

void test_framereader_get_guards() {
  FrameReader reader;
  TestVisionBuf dst(16, 16, 16);
  REQUIRE(!reader.get(0, nullptr));
  REQUIRE(!reader.get(-1, &dst.buf));
  REQUIRE(!reader.get(0, &dst.buf));  // empty packets_info & null decoder_
}

}  // namespace

int main() {
  return run_native_test([]() {
    test_open_validates_dimensions();
    test_copy_buffer_cpu_valid();
    test_copy_buffer_rejects_midstream_shrink();
    test_copy_buffer_rejects_non_yuv420p_and_null_planes();
    test_copy_buffer_rejects_bad_linesizes();
    test_copy_buffer_rejects_undersized_visionbuf();
    test_copy_buffer_hw_nv12();
    test_framereader_get_guards();
  });
}
