// 晴空：假的 dsound.dll（放在 engine-sim-app.exe 旁边，程序会先载入它）。
// 不需要声卡：程序往 DirectSound 缓冲区里写的声音，按「播放指针」走到哪里就原样存到文件（= 内录，样本一位不差，没有重采样）。
// 播放指针按真实时间走（QK_DS_SPEED 可以放慢，例如 0.5：程序的模拟会跟着慢下来，机器算不过来时不断音）。
// 播放指针追上了程序还没写的地方 = 断音（underrun），记下次数和位置，录完可以挑掉这些段。
//
// 环境变量：QK_DS_OUT（输出文件，默认 qk_dsound_capture.raw，旁边写一个 .json）、QK_DS_SPEED（默认 1）
//
// 锁步模式（QK_LOCKSTEP=1，2026-11-28 起录音一律用它）：
//   按真实时间走的播放指针有问题——机器慢、程序每帧又至少模拟 1/30 秒（avgFramerate 限在 30 以上），
//   模拟出来的比播放的多，合成器 1 秒的输入环形缓冲（不检查溢出）会被写满、绕回去覆盖 → 「pon」一声。
//   锁步：假 d3d11 在每次 Present 时调 QkPresentEnd，这里把
//     1) 程序看到的时间（RtlQueryPerformanceCounter，只对画画的主线程）往前推正好 1/60 秒，一帧之内时间不动；
//     2) 播放指针往前推正好 1/60 秒的样本（44100 Hz = 735 个）；
//     3) 按计划（QK_PLAN）在指定的帧往窗口 PostMessage 按键 / 滚轮（下一帧的 ProcessMessages 处理，帧级准确，不用前台焦点）。
//   程序看到的是一台「每秒正好 60 帧、声卡正好 44.1 kHz」的理想机器：机器快慢只影响录多久，不影响声音。
//   标记（mark）记在录音的样本位置上（<QK_DS_OUT>.marks），进度写 <QK_DS_OUT>.progress。
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <mmsystem.h>
#include <dsound.h>
#include <psapi.h>

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <cstdarg>
#include <string>
#include <thread>
#include <vector>
#include <fstream>
#include <sstream>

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
        m_lockstep = envOr("QK_LOCKSTEP", "0") == "1";
        if (m_lockstep) m_speed = 1;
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
        std::fprintf(f, "{\"lockstep\": %s, \"rate\": %lu, \"channels\": %u, \"bits\": %u, \"speed\": %.4f, \"buffer_bytes\": %lu, "
                        "\"start_qpc_s\": %.6f, \"frames\": %llu, \"underrun_frames\": %llu, \"underrun_events\": %llu, \"underruns\": [",
            m_lockstep ? "true" : "false", (unsigned long)m_fmt.nSamplesPerSec, m_fmt.nChannels, m_fmt.wBitsPerSample, m_speed, (unsigned long)m_size,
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
        if (m_lockstep) return;          // 锁步：不开线程，Present 一次推一帧（advance）
        m_run = true;
        m_thread = std::thread([this] { loop(); });
    }

public:
    bool capturing() const { return m_playing && m_looping && !m_primary && m_out != nullptr; }
    unsigned long long framesOut() const { return m_framesOut; }
    DWORD rate() const { return m_fmt.nSamplesPerSec; }
    unsigned long long underrunEvents() const { return m_underrunEvents; }

    // 锁步：播放指针往前走 frames 个样本，走过的原样写进文件（和 loop() 里一样）
    void advance(unsigned long long frames) {
        if (!capturing()) return;
        const DWORD align = m_fmt.nBlockAlign ? m_fmt.nBlockAlign : 4;
        unsigned long long play = m_playPos.load();
        for (unsigned long long k = 0; k < frames; ++k) {
            const DWORD off = (DWORD)(play % m_size);
            std::fwrite(m_data.data() + off, 1, align, m_out);
            if (m_anyWrite && play + align > m_writtenTo.load()) {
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
        if (++m_advCalls % 60 == 0) { std::fflush(m_out); writeInfo(); }
    }

private:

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
    bool m_lockstep = false;
    unsigned long long m_advCalls = 0;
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


// ============================================================== 锁步（QK_LOCKSTEP=1）
// 计划文件（QK_PLAN，community_capture.py 生成）：每行「帧号 动作 参数」，帧号从第一次 Present 算起（第 0 帧）：
//   down VK / up VK（虚拟键码，十进制）、wheel 数值（WHEEL_DELTA 单位，可正可负）、mark 名字（名字可带空格）
struct PlanItem { unsigned long long frame; std::string op; std::string arg; };

std::vector<PlanItem> g_plan;
size_t g_planPos = 0;
unsigned long long g_frame = 0;
bool g_lsStarted = false;
DWORD g_mainTid = 0;
volatile LONG g_inPresent = 0;
volatile LONGLONG g_vqpc = 0;
LONGLONG g_qpcBase = 0, g_qpcFreq = 0;
HWND g_hwnd = nullptr;
std::string g_outBase;
FILE *g_marks = nullptr;

void lsLog(const char *fmt, ...) {
    FILE *f = std::fopen((g_outBase + ".lockstep.log").c_str(), "a");
    if (!f) return;
    va_list ap;
    va_start(ap, fmt);
    std::vfprintf(f, fmt, ap);
    va_end(ap);
    std::fputc('\n', f);
    std::fclose(f);
}

typedef LONG(NTAPI *PFN_NtQPC)(PLARGE_INTEGER, PLARGE_INTEGER);
PFN_NtQPC g_ntQpc = nullptr;

LONGLONG realQpc() {
    LARGE_INTEGER c, f;
    g_ntQpc(&c, &f);
    if (f.QuadPart == g_qpcFreq || f.QuadPart == 0) return c.QuadPart;
    return (LONGLONG)((double)c.QuadPart * (double)g_qpcFreq / (double)f.QuadPart);
}

// 换掉 ntdll!RtlQueryPerformanceCounter（kernel32 / KernelBase 的 QueryPerformanceCounter、std::chrono 最后都到这里）：
// 主线程（画画、模拟、处理输入的那个）在 Present 之外看到的是虚拟时间；其他线程、以及 Present 里面（显卡驱动可能要等时间）看到真实时间
BOOLEAN NTAPI fakeRtlQpc(PLARGE_INTEGER c) {
    if (GetCurrentThreadId() == g_mainTid && g_inPresent == 0) c->QuadPart = g_vqpc;
    else c->QuadPart = realQpc();
    return TRUE;
}

BOOL WINAPI fakeQpc(LARGE_INTEGER *c) { fakeRtlQpc(c); return TRUE; }

// 改一个模块导入表里的 QueryPerformanceCounter（不改代码，最稳）；返回改了几处，exeSlot 记下 exe 自己那一格
int patchIat(HMODULE mod, void **exeSlot) {
    BYTE *base = (BYTE *)mod;
    auto dos = (IMAGE_DOS_HEADER *)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return 0;
    auto nt = (IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
    const auto &dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return 0;
    int n = 0;
    for (auto imp = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir.VirtualAddress); imp->Name; ++imp) {
        if (!imp->OriginalFirstThunk || !imp->FirstThunk) continue;
        auto oft = (IMAGE_THUNK_DATA *)(base + imp->OriginalFirstThunk);
        auto ft = (IMAGE_THUNK_DATA *)(base + imp->FirstThunk);
        for (; oft->u1.AddressOfData; ++oft, ++ft) {
            if (IMAGE_SNAP_BY_ORDINAL(oft->u1.Ordinal)) continue;
            auto ibn = (IMAGE_IMPORT_BY_NAME *)(base + oft->u1.AddressOfData);
            if (std::strcmp((const char *)ibn->Name, "QueryPerformanceCounter") != 0) continue;
            DWORD old;
            if (!VirtualProtect(&ft->u1.Function, sizeof(ft->u1.Function), PAGE_READWRITE, &old)) continue;
            ft->u1.Function = (ULONG_PTR)&fakeQpc;
            VirtualProtect(&ft->u1.Function, sizeof(ft->u1.Function), old, &old);
            if (exeSlot && !*exeSlot) *exeSlot = (void *)&ft->u1.Function;
            ++n;
        }
    }
    return n;
}

bool installQpcHook() {
    HMODULE nt = GetModuleHandleW(L"ntdll.dll");
    g_ntQpc = (PFN_NtQPC)GetProcAddress(nt, "NtQueryPerformanceCounter");
    void *target = (void *)GetProcAddress(nt, "RtlQueryPerformanceCounter");
    if (!g_ntQpc || !target) { lsLog("找不到 NtQueryPerformanceCounter / RtlQueryPerformanceCounter"); return false; }
    unsigned char patch[12] = {0x48, 0xB8, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xE0};   // mov rax, imm64; jmp rax
    void *fn = (void *)&fakeRtlQpc;
    std::memcpy(patch + 2, &fn, 8);
    DWORD old;
    if (!VirtualProtect(target, sizeof(patch), PAGE_EXECUTE_READWRITE, &old)) { lsLog("VirtualProtect 失败 %lu", GetLastError()); return false; }
    std::memcpy(target, patch, sizeof(patch));
    VirtualProtect(target, sizeof(patch), old, &old);
    FlushInstructionCache(GetCurrentProcess(), target, sizeof(patch));
    // 再改所有已载入模块（exe、msvcp140 等，除了我们自己）的导入表
    HMODULE self = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, (LPCWSTR)&fakeQpc, &self);
    HMODULE exe = GetModuleHandleW(nullptr);
    HMODULE mods[1024];
    DWORD need = 0;
    K32EnumProcessModules(GetCurrentProcess(), mods, sizeof(mods), &need);
    int total = 0, inExe = 0;
    void *exeSlot = nullptr;
    for (DWORD i = 0; i < need / sizeof(HMODULE) && i < 1024; ++i) {
        if (mods[i] == self || mods[i] == nt) continue;
        const int k = patchIat(mods[i], mods[i] == exe ? &exeSlot : nullptr);
        total += k;
        if (mods[i] == exe) inExe = k;
    }
    // 自检：经过 exe 自己的导入表调一次、经过 kernel32 调一次，都应该拿到虚拟时间
    LARGE_INTEGER t1 = {}, t2 = {};
    if (exeSlot) (*(BOOL(WINAPI **)(LARGE_INTEGER *))exeSlot)(&t1);
    auto k32 = (BOOL(WINAPI *)(LARGE_INTEGER *))GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "QueryPerformanceCounter");
    if (k32) k32(&t2);
    const bool okExe = exeSlot && t1.QuadPart == g_vqpc;
    const bool okK32 = t2.QuadPart == g_vqpc;
    lsLog("QPC 钩子：导入表改了 %d 处（exe %d 处）；经 exe 导入表 %s，经 kernel32 %s（虚拟 = %lld，频率 %lld）",
        total, inExe, okExe ? "好" : (exeSlot ? "没生效" : "exe 没导入"), okK32 ? "好" : "没生效", (LONGLONG)g_vqpc, g_qpcFreq);
    // delta 的计时（ysTimingSystem）编在 exe 里：exe 那条路必须是虚拟时间；exe 不直接导入时退而看 kernel32
    return exeSlot ? okExe : okK32;
}

void loadPlan() {
    const std::string path = envOr("QK_PLAN", "");
    std::ifstream in(path);
    std::string line;
    while (std::getline(in, line)) {
        if (line.empty() || line[0] == '#') continue;
        std::istringstream ss(line);
        PlanItem it;
        ss >> it.frame >> it.op;
        std::getline(ss, it.arg);
        while (!it.arg.empty() && (it.arg[0] == ' ' || it.arg[0] == '\t')) it.arg.erase(0, 1);
        while (!it.arg.empty() && (it.arg.back() == '\r' || it.arg.back() == '\n')) it.arg.pop_back();
        g_plan.push_back(it);
    }
    lsLog("计划 %s：%zu 条，最后一帧 %llu", path.c_str(), g_plan.size(), g_plan.empty() ? 0ULL : g_plan.back().frame);
}

FakeBuffer *captureBuffer() {
    std::lock_guard<std::mutex> l(g_listMutex);
    for (auto *b : g_buffers) if (b->capturing()) return b;
    return nullptr;
}

void doItem(const PlanItem &it) {
    if (it.op == "down" || it.op == "up") {
        const WPARAM vk = (WPARAM)std::atoi(it.arg.c_str());
        const UINT scan = MapVirtualKeyW((UINT)vk, MAPVK_VK_TO_VSC);
        const LPARAM lp = it.op == "down" ? (LPARAM)(1 | (scan << 16)) : (LPARAM)(0xC0000001u | (scan << 16));
        PostMessageW(g_hwnd, it.op == "down" ? WM_KEYDOWN : WM_KEYUP, vk, lp);
    }
    else if (it.op == "wheel") {
        long v = std::atol(it.arg.c_str());
        while (v != 0) {      // 一条消息最多 ±32000；同一帧里几条加起来（程序按一帧的滚轮总量算）
            const long d = v > 32000 ? 32000 : (v < -32000 ? -32000 : v);
            PostMessageW(g_hwnd, WM_MOUSEWHEEL, MAKEWPARAM(0, (WORD)(short)d), 0);
            v -= d;
        }
    }
    else if (it.op == "mark") {
        FakeBuffer *b = captureBuffer();
        const unsigned long long pos = b ? b->framesOut() : 0;
        const double rate = b ? (double)b->rate() : 44100.0;
        if (g_marks) { std::fprintf(g_marks, "%llu\t%.6f\t%llu\t%s\n", pos, pos / rate, g_frame, it.arg.c_str()); std::fflush(g_marks); }
    }
}

void presentEnd(HWND hwnd) {
    if (!g_lsStarted) {
        g_lsStarted = true;
        g_mainTid = GetCurrentThreadId();
        g_hwnd = hwnd;
        LARGE_INTEGER f, c;
        QueryPerformanceFrequency(&f);
        QueryPerformanceCounter(&c);
        g_qpcFreq = f.QuadPart;
        g_qpcBase = c.QuadPart;
        g_vqpc = g_qpcBase;
        g_outBase = envOr("QK_DS_OUT", "qk_dsound_capture.raw");
        g_marks = std::fopen((g_outBase + ".marks").c_str(), "w");
        loadPlan();
        g_frame = 0;
        if (!installQpcHook()) {
            // 钩子不成功 = 程序还按真实时间算帧长，模拟和播放对不上（又会溢出、爆音）：不录，马上退出
            lsLog("FAIL QPC 钩子失败：不能保证锁步，退出");
            g_plan.clear();
            PlanItem esc{0, "down", "27"};
            doItem(esc);
            if (FILE *f = std::fopen((g_outBase + ".progress").c_str(), "w")) { std::fprintf(f, "FAIL qpc\n"); std::fclose(f); }
            return;
        }
    }
    else {
        ++g_frame;
        g_vqpc = g_qpcBase + (LONGLONG)((g_frame * (unsigned long long)g_qpcFreq) / 60ULL);
        if (FakeBuffer *b = captureBuffer()) {
            const unsigned long long r = b->rate();
            b->advance((g_frame * r) / 60ULL - ((g_frame - 1) * r) / 60ULL);
        }
    }
    while (g_planPos < g_plan.size() && g_plan[g_planPos].frame <= g_frame) doItem(g_plan[g_planPos++]);
    if (g_frame % 30 == 0) {
        FakeBuffer *b = captureBuffer();
        if (FILE *f = std::fopen((g_outBase + ".progress").c_str(), "w")) {
            std::fprintf(f, "%llu %zu %zu %llu %llu\n", g_frame, g_planPos, g_plan.size(), b ? b->framesOut() : 0ULL, b ? b->underrunEvents() : 0ULL);
            std::fclose(f);
        }
    }
}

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

// 假 d3d11 的 Present 前后调这两个（锁步模式）
void WINAPI QkPresentBegin() { InterlockedIncrement(&g_inPresent); }
void WINAPI QkPresentEnd(HWND hwnd) {
    InterlockedDecrement(&g_inPresent);
    presentEnd(hwnd);
}
int WINAPI QkLockstepEnabled() { return envOr("QK_LOCKSTEP", "0") == "1" ? 1 : 0; }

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
