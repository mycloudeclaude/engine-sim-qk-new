// 晴空：假的 d3d11.dll（放在 engine-sim-app.exe 旁边）。GitHub 的 Windows 机器没有显卡（Hyper-V Video），
// 程序只用 D3D_DRIVER_TYPE_HARDWARE 建设备，建不起来就崩（0xC0000005）。这里转给系统的 d3d11.dll，硬件建不起来就改用 WARP（CPU 软件渲染）。
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11.h>
#include <cstdio>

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
    return hr;
}

extern "C" HRESULT WINAPI D3D11CreateDeviceAndSwapChain(IDXGIAdapter *adapter, D3D_DRIVER_TYPE type, HMODULE sw, UINT flags,
    const D3D_FEATURE_LEVEL *levels, UINT nLevels, UINT sdk, const DXGI_SWAP_CHAIN_DESC *scd, IDXGISwapChain **sc,
    ID3D11Device **dev, D3D_FEATURE_LEVEL *got, ID3D11DeviceContext **ctx) {
    auto real = (PFN_D3D11_CREATE_DEVICE_AND_SWAP_CHAIN)GetProcAddress(realD3D11(), "D3D11CreateDeviceAndSwapChain");
    HRESULT hr = real(adapter, type, sw, flags, levels, nLevels, sdk, scd, sc, dev, got, ctx);
    if (FAILED(hr) && type == D3D_DRIVER_TYPE_HARDWARE)
        hr = real(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, flags & ~D3D11_CREATE_DEVICE_DEBUG, levels, nLevels, sdk, scd, sc, dev, got, ctx);
    return hr;
}
