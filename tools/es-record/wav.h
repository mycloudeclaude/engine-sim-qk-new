// 极简 WAV 读写（不依赖 delta-studio，Linux / Windows 都能用）
#ifndef QK_ES_RECORD_WAV_H
#define QK_ES_RECORD_WAV_H

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <algorithm>
#include <string>
#include <vector>

namespace qk {

    // 读 PCM16 / PCM24 / PCM32 / float32 的 WAV，多声道只取第一个声道，转成 int16（引擎的冲击响应接口要 int16）
    inline bool readWavMono16(const std::string &path, std::vector<int16_t> &out, int *sampleRate = nullptr) {
        FILE *f = std::fopen(path.c_str(), "rb");
        if (f == nullptr) return false;

        std::vector<uint8_t> d;
        uint8_t buf[65536];
        size_t n;
        while ((n = std::fread(buf, 1, sizeof(buf), f)) > 0) d.insert(d.end(), buf, buf + n);
        std::fclose(f);

        if (d.size() < 12 || std::memcmp(d.data(), "RIFF", 4) != 0 || std::memcmp(d.data() + 8, "WAVE", 4) != 0) return false;

        auto u16 = [&](size_t o) { return (uint32_t)d[o] | ((uint32_t)d[o + 1] << 8); };
        auto u32 = [&](size_t o) { return u16(o) | (u16(o + 2) << 16); };

        int fmt = 0, channels = 0, bits = 0, rate = 0;
        size_t pos = 12;
        while (pos + 8 <= d.size()) {
            const uint32_t size = u32(pos + 4);
            const size_t body = pos + 8;
            if (std::memcmp(d.data() + pos, "fmt ", 4) == 0 && body + 16 <= d.size()) {
                fmt = (int)u16(body);
                channels = (int)u16(body + 2);
                rate = (int)u32(body + 4);
                bits = (int)u16(body + 14);
                if (fmt == 0xFFFE && size >= 26) fmt = (int)u16(body + 24);  // WAVE_FORMAT_EXTENSIBLE
            }
            else if (std::memcmp(d.data() + pos, "data", 4) == 0 && channels > 0) {
                const size_t end = std::min(d.size(), body + size);
                const int bytes = bits / 8;
                const size_t frame = (size_t)bytes * channels;
                out.clear();
                for (size_t p = body; p + frame <= end; p += frame) {
                    double v = 0;
                    if (fmt == 1 && bits == 16) v = (int16_t)u16(p) / 32768.0;
                    else if (fmt == 1 && bits == 24) {
                        int32_t x = (int32_t)(d[p] | (d[p + 1] << 8) | (d[p + 2] << 16));
                        if (x & 0x800000) x |= ~0xFFFFFF;
                        v = x / 8388608.0;
                    }
                    else if (fmt == 1 && bits == 32) v = (int32_t)u32(p) / 2147483648.0;
                    else if (fmt == 3 && bits == 32) { float x; std::memcpy(&x, &d[p], 4); v = x; }
                    else return false;
                    if (v > 1) v = 1;
                    if (v < -1) v = -1;
                    out.push_back((int16_t)(v * 32767.0));
                }
                if (sampleRate != nullptr) *sampleRate = rate;
                return true;
            }
            pos = body + size + (size & 1);
        }
        return false;
    }

    // 写单声道 float32 WAV
    inline bool writeWavFloat(const std::string &path, const std::vector<float> &s, int rate) {
        FILE *f = std::fopen(path.c_str(), "wb");
        if (f == nullptr) return false;
        auto w32 = [&](uint32_t v) { std::fwrite(&v, 4, 1, f); };
        auto w16 = [&](uint16_t v) { std::fwrite(&v, 2, 1, f); };
        const uint32_t dataBytes = (uint32_t)(s.size() * 4);
        std::fwrite("RIFF", 1, 4, f); w32(36 + dataBytes); std::fwrite("WAVE", 1, 4, f);
        std::fwrite("fmt ", 1, 4, f); w32(16); w16(3); w16(1); w32(rate); w32(rate * 4); w16(4); w16(32);
        std::fwrite("data", 1, 4, f); w32(dataBytes);
        std::fwrite(s.data(), 4, s.size(), f);
        std::fclose(f);
        return true;
    }

} /* namespace qk */

#endif /* QK_ES_RECORD_WAV_H */
