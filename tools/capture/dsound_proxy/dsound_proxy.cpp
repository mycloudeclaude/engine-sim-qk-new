// 晴空：假的 dsound.dll（放在 engine-sim-app.exe 旁边，程序会先载入它）。
// 不需要声卡：程序往 DirectSound 缓冲区里写的声音，按「播放指针」走到哪里就原样存到文件（= 内录，样本一位不差，没有重采样）。
// 播放指针按真实时间走（QK_DS_SPEED 可以放慢，例如 0.5：程序的模拟会跟着慢下来，机器算不过来时不断音）。
// 播放指针追上了程序还没写的地方 = 断音（underrun），记下次数和位置，录完可以挑掉这些段。
//
// 环境变量：QK_DS_OUT（输出文件，默认 qk_dsound_capture.raw，旁边写一个 .json）、QK_DS_SPEED（默认 1）
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <mmsystem.h>
#include <dsound.h>

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace {

double qpcNow() {
    static LARGE_INTEGER f = [] { LARGE_INTEGER x; QueryPerformanceFrequency(&x); return x; }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
}

std::string envOr(const char *k, const char *d) {
    const char *v = std::getenv(k);
    return (v && *v) ? v : d;
}

class FakeBuffer;
std::mutex g_listMutex;
std::vector<FakeBuffer *> g_buffers;
int g_bufferCount = 0;

class FakeBuffer : public IDirectSoundBuffer8 {
public:
    FakeBuffer(LPCDSBUFFERDESC desc) {
        m_size = desc->dwBufferBytes;
        m_data.assign(m_size ? m_size : 4, 0);
        if (desc->lpwfxFormat) m_fmt = *desc->lpwfxFormat;
        else { std::memset(&m_fmt, 0, sizeof(m_fmt)); m_fmt.wFormatTag = WAVE_FORMAT_PCM; m_fmt.nChannels = 2; m_fmt.nSamplesPerSec = 44100; m_fmt.wBitsPerSample = 16; m_fmt.nBlockAlign = 4; m_fmt.nAvgBytesPerSec = 176400; }
        m_primary = (desc->dwFlags & DSBCAPS_PRIMARYBUFFER) != 0;
        m_speed = std::atof(envOr("QK_DS_SPEED", "1").c_str());
        if (m_speed <= 0) m_speed = 1;
        std::lock_guard<std::mutex> l(g_listMutex);
        m_index = g_bufferCount++;
        g_buffers.push_back(this);
    }

    // ---- IUnknown
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, LPVOID *ppv) override {
        if (riid == IID_IUnknown || riid == IID_IDirectSoundBuffer || riid == IID_IDirectSoundBuffer8) {
            *ppv = static_cast<IDirectSoundBuffer8 *>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++m_ref; }
    ULONG STDMETHODCALLTYPE Release() override {
        const ULONG r = --m_ref;
        if (r == 0) { stopThread(); writeInfo(); }   // 不 delete：退出前可能还有人拿着指针，几 MB 不在乎
        return r;
    }

    // ---- IDirectSoundBuffer
    HRESULT STDMETHODCALLTYPE GetCaps(LPDSBCAPS caps) override {
        caps->dwFlags = DSBCAPS_GETCURRENTPOSITION2 | DSBCAPS_CTRLVOLUME | DSBCAPS_CTRLPAN | DSBCAPS_GLOBALFOCUS;
        caps->dwBufferBytes = m_size; caps->dwUnlockTransferRate = 0; caps->dwPlayCpuOverhead = 0;
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE GetCurrentPosition(LPDWORD play, LPDWORD write) override {
        const unsigned long long p = m_playPos.load();
        const DWORD pp = (DWORD)(p % m_size);
        if (play) *play = pp;
        if (write) {
            // 真声卡的写指针在播放指针前面一点（约 10 ms）
            const DWORD lead = (DWORD)(m_fmt.nAvgBytesPerSec / 100) / m_fmt.nBlockAlign * m_fmt.nBlockAlign;
            *write = (pp + lead) % m_size;
        }
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE GetFormat(LPWAVEFORMATEX f, DWORD sz, LPDWORD written) override {
        const DWORD n = sizeof(WAVEFORMATEX) < sz ? (DWORD)sizeof(WAVEFORMATEX) : sz;
        if (f) std::memcpy(f, &m_fmt, n);
        if (written) *written = n;
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE GetVolume(LPLONG v) override { *v = m_volume; return DS_OK; }
    HRESULT STDMETHODCALLTYPE GetPan(LPLONG v) override { *v = m_pan; return DS_OK; }
    HRESULT STDMETHODCALLTYPE GetFrequency(LPDWORD v) override { *v = m_fmt.nSamplesPerSec; return DS_OK; }
    HRESULT STDMETHODCALLTYPE GetStatus(LPDWORD s) override {
        *s = m_playing ? (DSBSTATUS_PLAYING | (m_looping ? DSBSTATUS_LOOPING : 0)) : 0;
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE Initialize(LPDIRECTSOUND, LPCDSBUFFERDESC) override { return DSERR_ALREADYINITIALIZED; }
    HRESULT STDMETHODCALLTYPE Lock(DWORD offset, DWORD bytes, LPVOID *p1, LPDWORD n1, LPVOID *p2, LPDWORD n2, DWORD flags) override {
        if (flags & DSBLOCK_FROMWRITECURSOR) { DWORD w; GetCurrentPosition(nullptr, &w); offset = w; }
        if (flags & DSBLOCK_ENTIREBUFFER) { offset = 0; bytes = m_size; }
        offset %= m_size;
        if (bytes > m_size) bytes = m_size;
        const DWORD first = (bytes <= m_size - offset) ? bytes : m_size - offset;
        *p1 = m_data.data() + offset;
        *n1 = first;
        if (p2) *p2 = (bytes > first) ? m_data.data() : nullptr;
        if (n2) *n2 = bytes - first;
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE Play(DWORD, DWORD, DWORD flags) override {
        m_looping = (flags & DSBPLAY_LOOPING) != 0;
        if (!m_playing) {
            m_playing = true;
            if (!m_primary && m_looping) startThread();
        }
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE SetCurrentPosition(DWORD pos) override {
        unsigned long long p = m_playPos.load();
        p = p - (p % m_size) + (pos % m_size);
        m_playPos = p;
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE SetFormat(LPCWAVEFORMATEX f) override { if (f) m_fmt = *f; return DS_OK; }
    HRESULT STDMETHODCALLTYPE SetVolume(LONG v) override { m_volume = v; return DS_OK; }
    HRESULT STDMETHODCALLTYPE SetPan(LONG v) override { m_pan = v; return DS_OK; }
    HRESULT STDMETHODCALLTYPE SetFrequency(DWORD) override { return DS_OK; }
    HRESULT STDMETHODCALLTYPE Stop() override { m_playing = false; return DS_OK; }
    HRESULT STDMETHODCALLTYPE Unlock(LPVOID p1, DWORD n1, LPVOID p2, DWORD n2) override {
        // 程序写到了哪里（换算成「一直往前数」的位置，用来判断断音）
        const BYTE *base = m_data.data();
        DWORD endOff;
        if (p2 && n2) endOff = (DWORD)((const BYTE *)p2 - base) + n2;
        else endOff = (DWORD)((const BYTE *)p1 - base) + n1;
        endOff %= m_size;
        const unsigned long long play = m_playPos.load();
        unsigned long long v = play - (play % m_size) + endOff;
        if (v < play) v += m_size;
        m_writtenTo = v;
        m_anyWrite = true;
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE Restore() override { return DS_OK; }

    // ---- IDirectSoundBuffer8
    HRESULT STDMETHODCALLTYPE SetFX(DWORD, LPDSEFFECTDESC, LPDWORD) override { return DSERR_CONTROLUNAVAIL; }
    HRESULT STDMETHODCALLTYPE AcquireResources(DWORD, DWORD, LPDWORD) override { return DS_OK; }
    HRESULT STDMETHODCALLTYPE GetObjectInPath(REFGUID, DWORD, REFGUID, LPVOID *p) override { *p = nullptr; return DSERR_OBJECTNOTFOUND; }

    void writeInfo() {
        if (m_outPath.empty()) return;
        FILE *f = std::fopen((m_outPath + ".json").c_str(), "w");
        if (!f) return;
        std::fprintf(f, "{\"rate\": %lu, \"channels\": %u, \"bits\": %u, \"speed\": %.4f, \"buffer_bytes\": %lu, "
                        "\"start_qpc_s\": %.6f, \"frames\": %llu, \"underrun_frames\": %llu, \"underrun_events\": %llu, \"underruns\": [",
            (unsigned long)m_fmt.nSamplesPerSec, m_fmt.nChannels, m_fmt.wBitsPerSample, m_speed, (unsigned long)m_size,
            m_startQpc, (unsigned long long)m_framesOut, (unsigned long long)m_underrunFrames, (unsigned long long)m_underrunEvents);
        std::lock_guard<std::mutex> l(m_evMutex);
        for (size_t i = 0; i < m_underrunAt.size() && i < 2000; ++i) std::fprintf(f, "%s%llu", i ? ", " : "", m_underrunAt[i]);
        std::fprintf(f, "]}\n");
        std::fclose(f);
    }

    void stopThread() {
        m_run = false;
        if (m_thread.joinable()) m_thread.join();
        if (m_out) { std::fclose(m_out); m_out = nullptr; }
    }

private:
    void startThread() {
        std::string out = envOr("QK_DS_OUT", "qk_dsound_capture.raw");
        if (m_index > 0) out += "." + std::to_string(m_index);
        m_outPath = out;
        m_out = std::fopen(out.c_str(), "wb");
        m_run = true;
        m_thread = std::thread([this] { loop(); });
    }

    // 播放指针按（放慢后的）真实时间往前走，走过的那段原样写进文件
    void loop() {
        const DWORD align = m_fmt.nBlockAlign ? m_fmt.nBlockAlign : 4;
        const double fps = (double)m_fmt.nSamplesPerSec * m_speed;
        m_startQpc = qpcNow();
        double t0 = m_startQpc, done = 0;
        double lastInfo = t0;
        timeBeginPeriod(1);
        while (m_run) {
            Sleep(1);
            if (!m_playing) { t0 = qpcNow() - done / fps; continue; }
            const double now = qpcNow();
            const unsigned long long target = (unsigned long long)((now - t0) * fps);
            if (target <= done) continue;
            const unsigned long long frames = target - (unsigned long long)done;
            unsigned long long play = m_playPos.load();
            for (unsigned long long k = 0; k < frames; ++k) {
                const DWORD off = (DWORD)(play % m_size);
                if (m_out) std::fwrite(m_data.data() + off, 1, align, m_out);
                if (m_anyWrite && play + align > m_writtenTo.load()) {
                    // 程序还没写到这里：断音
                    if (!m_inUnderrun) {
                        ++m_underrunEvents;
                        std::lock_guard<std::mutex> l(m_evMutex);
                        m_underrunAt.push_back(m_framesOut);
                    }
                    m_inUnderrun = true;
                    ++m_underrunFrames;
                }
                else m_inUnderrun = false;
                play += align;
                ++m_framesOut;
            }
            m_playPos = play;
            done += (double)frames;
            if (now - lastInfo > 1.0) { lastInfo = now; if (m_out) std::fflush(m_out); writeInfo(); }
        }
        timeEndPeriod(1);
        writeInfo();
    }

    std::atomic<ULONG> m_ref{1};
    std::vector<BYTE> m_data;
    DWORD m_size = 0;
    WAVEFORMATEX m_fmt{};
    bool m_primary = false;
    std::atomic<bool> m_playing{false}, m_looping{false}, m_run{false}, m_anyWrite{false};
    std::atomic<unsigned long long> m_playPos{0}, m_writtenTo{0};
    LONG m_volume = 0, m_pan = 0;
    double m_speed = 1, m_startQpc = 0;
    int m_index = 0;
    std::thread m_thread;
    FILE *m_out = nullptr;
    std::string m_outPath;
    unsigned long long m_framesOut = 0, m_underrunFrames = 0, m_underrunEvents = 0;
    bool m_inUnderrun = false;
    std::mutex m_evMutex;
    std::vector<unsigned long long> m_underrunAt;
};

class FakeDS8 : public IDirectSound8 {
public:
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, LPVOID *ppv) override {
        if (riid == IID_IUnknown || riid == IID_IDirectSound || riid == IID_IDirectSound8) {
            *ppv = static_cast<IDirectSound8 *>(this); AddRef(); return S_OK;
        }
        *ppv = nullptr; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++m_ref; }
    ULONG STDMETHODCALLTYPE Release() override { return --m_ref; }
    HRESULT STDMETHODCALLTYPE CreateSoundBuffer(LPCDSBUFFERDESC desc, LPDIRECTSOUNDBUFFER *pp, LPUNKNOWN) override {
        if (!desc || !pp) return DSERR_INVALIDPARAM;
        *pp = new FakeBuffer(desc);
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE GetCaps(LPDSCAPS caps) override {
        const DWORD sz = caps->dwSize; std::memset(caps, 0, sz); caps->dwSize = sz;
        caps->dwFlags = DSCAPS_PRIMARY16BIT | DSCAPS_PRIMARYSTEREO | DSCAPS_SECONDARY16BIT | DSCAPS_SECONDARYSTEREO | DSCAPS_CONTINUOUSRATE;
        caps->dwMinSecondarySampleRate = 100; caps->dwMaxSecondarySampleRate = 200000;
        return DS_OK;
    }
    HRESULT STDMETHODCALLTYPE DuplicateSoundBuffer(LPDIRECTSOUNDBUFFER, LPDIRECTSOUNDBUFFER *pp) override { *pp = nullptr; return DSERR_UNSUPPORTED; }
    HRESULT STDMETHODCALLTYPE SetCooperativeLevel(HWND, DWORD) override { return DS_OK; }
    HRESULT STDMETHODCALLTYPE Compact() override { return DS_OK; }
    HRESULT STDMETHODCALLTYPE GetSpeakerConfig(LPDWORD c) override { *c = DSSPEAKER_STEREO; return DS_OK; }
    HRESULT STDMETHODCALLTYPE SetSpeakerConfig(DWORD) override { return DS_OK; }
    HRESULT STDMETHODCALLTYPE Initialize(LPCGUID) override { return DS_OK; }
    HRESULT STDMETHODCALLTYPE VerifyCertification(LPDWORD c) override { *c = DS_CERTIFIED; return DS_OK; }
private:
    std::atomic<ULONG> m_ref{1};
};

const GUID kDeviceGuid = {0x7a1c0e51, 0x4b2d, 0x4c3e, {0x9a, 0x11, 0x51, 0x4b, 0x43, 0x41, 0x50, 0x31}};

}  // namespace

extern "C" {

HRESULT WINAPI DirectSoundCreate8(LPCGUID, LPDIRECTSOUND8 *pp, LPUNKNOWN) {
    *pp = new FakeDS8();
    return DS_OK;
}

HRESULT WINAPI DirectSoundCreate(LPCGUID, LPDIRECTSOUND *pp, LPUNKNOWN) {
    *pp = new FakeDS8();
    return DS_OK;
}

HRESULT WINAPI DirectSoundEnumerateA(LPDSENUMCALLBACKA cb, LPVOID ctx) {
    if (cb) {
        if (cb(nullptr, "QK Capture (primary)", "", ctx)) {
            GUID g = kDeviceGuid;
            cb(&g, "QK Capture", "qk_dsound", ctx);
        }
    }
    return DS_OK;
}

HRESULT WINAPI DirectSoundEnumerateW(LPDSENUMCALLBACKW cb, LPVOID ctx) {
    if (cb) {
        if (cb(nullptr, L"QK Capture (primary)", L"", ctx)) {
            GUID g = kDeviceGuid;
            cb(&g, L"QK Capture", L"qk_dsound", ctx);
        }
    }
    return DS_OK;
}

HRESULT WINAPI GetDeviceID(LPCGUID, LPGUID dest) {
    if (dest) *dest = kDeviceGuid;
    return DS_OK;
}

}  // extern "C"

BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_DETACH) {
        std::lock_guard<std::mutex> l(g_listMutex);
        for (auto *b : g_buffers) b->writeInfo();
    }
    return TRUE;
}
