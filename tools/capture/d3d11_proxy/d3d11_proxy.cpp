// 晴空：假的 d3d11.dll（放在 engine-sim-app.exe 旁边）。GitHub 的 Windows 机器没有显卡（Hyper-V Video），
// 程序只用 D3D_DRIVER_TYPE_HARDWARE 建设备，建不起来就崩（0xC0000005）。这里转给系统的 d3d11.dll，硬件建不起来就改用 WARP（CPU 软件渲染）。
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <cstdio>

// 锁步（QK_LOCKSTEP=1，见 dsound_proxy.cpp）：每次 Present 前后通知假 dsound.dll（它推进虚拟时间、播放指针、执行按键计划）。
// 做法：设备建好后拿到 DXGI factory，换掉它虚表里的 CreateSwapChain / CreateSwapChainForHwnd；交换链建好后换掉它虚表里的 Present。
typedef void(WINAPI *PFN_QkBegin)();
typedef void(WINAPI *PFN_QkEnd)(HWND);
typedef int(WINAPI *PFN_QkEnabled)();
static PFN_QkBegin g_qkBegin = nullptr;
static PFN_QkEnd g_qkEnd = nullptr;

typedef HRESULT(STDMETHODCALLTYPE *PFN_Present)(IDXGISwapChain *, UINT, UINT);
typedef HRESULT(STDMETHODCALLTYPE *PFN_CSC)(IDXGIFactory *, IUnknown *, DXGI_SWAP_CHAIN_DESC *, IDXGISwapChain **);
typedef HRESULT(STDMETHODCALLTYPE *PFN_CSCH)(IDXGIFactory2 *, IUnknown *, HWND, const DXGI_SWAP_CHAIN_DESC1 *,
    const DXGI_SWAP_CHAIN_FULLSCREEN_DESC *, IDXGIOutput *, IDXGISwapChain1 **);
static PFN_Present g_present = nullptr;
static PFN_CSC g_csc = nullptr;
static PFN_CSCH g_csch = nullptr;
static HWND g_scWnd = nullptr;

static HMODULE realD3D11() {
    static HMODULE h = [] {
        wchar_t path[MAX_PATH];
        GetSystemDirectoryW(path, MAX_PATH);
        wcscat_s(path, L"\\d3d11.dll");
        return LoadLibraryW(path);
    }();
    return h;
}

static void logLine(const char *msg, HRESULT hr) {
    FILE *f = nullptr;
    if (fopen_s(&f, "qk_d3d11_proxy.log", "a") == 0 && f) { fprintf(f, "%s hr=0x%08lX\n", msg, (unsigned long)hr); fclose(f); }
}

static void *patchSlot(void *obj, int slot, void *fn) {
    void **vt = *(void ***)obj;
    void *old = vt[slot];
    if (old == fn) return nullptr;
    DWORD prot;
    VirtualProtect(&vt[slot], sizeof(void *), PAGE_EXECUTE_READWRITE, &prot);
    vt[slot] = fn;
    VirtualProtect(&vt[slot], sizeof(void *), prot, &prot);
    return old;
}

static HRESULT STDMETHODCALLTYPE myPresent(IDXGISwapChain *sc, UINT sync, UINT flags) {
    g_qkBegin();
    HRESULT hr = g_present(sc, sync, flags);
    if (!g_scWnd) { DXGI_SWAP_CHAIN_DESC d; if (SUCCEEDED(sc->GetDesc(&d))) g_scWnd = d.OutputWindow; }
    g_qkEnd(g_scWnd);
    return hr;
}

static void hookSwapChain(IDXGISwapChain *sc) {
    if (!sc) return;
    void *old = patchSlot(sc, 8, (void *)&myPresent);      // IDXGISwapChain::Present
    if (old) { g_present = (PFN_Present)old; logLine("Present hooked", S_OK); }
}

static HRESULT STDMETHODCALLTYPE myCSC(IDXGIFactory *f, IUnknown *dev, DXGI_SWAP_CHAIN_DESC *d, IDXGISwapChain **sc) {
    HRESULT hr = g_csc(f, dev, d, sc);
    if (SUCCEEDED(hr) && sc) hookSwapChain(*sc);
    return hr;
}

static HRESULT STDMETHODCALLTYPE myCSCH(IDXGIFactory2 *f, IUnknown *dev, HWND w, const DXGI_SWAP_CHAIN_DESC1 *d,
    const DXGI_SWAP_CHAIN_FULLSCREEN_DESC *fd, IDXGIOutput *o, IDXGISwapChain1 **sc) {
    HRESULT hr = g_csch(f, dev, w, d, fd, o, sc);
    if (SUCCEEDED(hr) && sc) { g_scWnd = w; hookSwapChain(*sc); }
    return hr;
}

static void hookFactory(ID3D11Device *dev) {
    HMODULE ds = GetModuleHandleW(L"dsound.dll");
    if (!ds) ds = LoadLibraryW(L"dsound.dll");     // 程序目录里的就是我们的假 dsound.dll
    if (!ds || !dev) return;
    auto en = (PFN_QkEnabled)GetProcAddress(ds, "QkLockstepEnabled");
    g_qkBegin = (PFN_QkBegin)GetProcAddress(ds, "QkPresentBegin");
    g_qkEnd = (PFN_QkEnd)GetProcAddress(ds, "QkPresentEnd");
    if (!en || !g_qkBegin || !g_qkEnd || !en()) return;
    IDXGIDevice *dd = nullptr;
    IDXGIAdapter *ad = nullptr;
    IDXGIFactory2 *f2 = nullptr;
    IDXGIFactory1 *f1 = nullptr;
    if (SUCCEEDED(dev->QueryInterface(__uuidof(IDXGIDevice), (void **)&dd)) && SUCCEEDED(dd->GetAdapter(&ad))) {
        if (SUCCEEDED(ad->GetParent(__uuidof(IDXGIFactory2), (void **)&f2))) {
            void *o = patchSlot(f2, 15, (void *)&myCSCH);     // IDXGIFactory2::CreateSwapChainForHwnd
            if (o) g_csch = (PFN_CSCH)o;
            o = patchSlot(f2, 10, (void *)&myCSC);            // IDXGIFactory::CreateSwapChain
            if (o) g_csc = (PFN_CSC)o;
            logLine("factory2 hooked", S_OK);
            f2->Release();
        }
        else if (SUCCEEDED(ad->GetParent(__uuidof(IDXGIFactory1), (void **)&f1))) {
            void *o = patchSlot(f1, 10, (void *)&myCSC);
            if (o) g_csc = (PFN_CSC)o;
            logLine("factory1 hooked", S_OK);
            f1->Release();
        }
    }
    if (ad) ad->Release();
    if (dd) dd->Release();
}

extern "C" HRESULT WINAPI D3D11CreateDevice(IDXGIAdapter *adapter, D3D_DRIVER_TYPE type, HMODULE sw, UINT flags,
    const D3D_FEATURE_LEVEL *levels, UINT nLevels, UINT sdk, ID3D11Device **dev, D3D_FEATURE_LEVEL *got, ID3D11DeviceContext **ctx) {
    auto real = (PFN_D3D11_CREATE_DEVICE)GetProcAddress(realD3D11(), "D3D11CreateDevice");
    if (!real) { logLine("no real D3D11CreateDevice", E_FAIL); return E_FAIL; }
    HRESULT hr = real(adapter, type, sw, flags, levels, nLevels, sdk, dev, got, ctx);
    logLine("D3D11CreateDevice (as asked)", hr);
    if (FAILED(hr) && type == D3D_DRIVER_TYPE_HARDWARE) {
        hr = real(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, flags & ~D3D11_CREATE_DEVICE_DEBUG, levels, nLevels, sdk, dev, got, ctx);
        logLine("D3D11CreateDevice WARP", hr);
    }
    if (SUCCEEDED(hr) && dev && *dev) hookFactory(*dev);
    return hr;
}

extern "C" HRESULT WINAPI D3D11CreateDeviceAndSwapChain(IDXGIAdapter *adapter, D3D_DRIVER_TYPE type, HMODULE sw, UINT flags,
    const D3D_FEATURE_LEVEL *levels, UINT nLevels, UINT sdk, const DXGI_SWAP_CHAIN_DESC *scd, IDXGISwapChain **sc,
    ID3D11Device **dev, D3D_FEATURE_LEVEL *got, ID3D11DeviceContext **ctx) {
    auto real = (PFN_D3D11_CREATE_DEVICE_AND_SWAP_CHAIN)GetProcAddress(realD3D11(), "D3D11CreateDeviceAndSwapChain");
    HRESULT hr = real(adapter, type, sw, flags, levels, nLevels, sdk, scd, sc, dev, got, ctx);
    if (FAILED(hr) && type == D3D_DRIVER_TYPE_HARDWARE)
        hr = real(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, flags & ~D3D11_CREATE_DEVICE_DEBUG, levels, nLevels, sdk, scd, sc, dev, got, ctx);
    if (SUCCEEDED(hr) && dev && *dev) hookFactory(*dev);
    if (SUCCEEDED(hr) && sc && *sc && g_qkEnd) hookSwapChain(*sc);
    return hr;
}
