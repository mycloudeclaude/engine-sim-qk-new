#include "../include/engine_sim_application.h"

#include <iostream>
#include <string>

int WINAPI WinMain(
    _In_ HINSTANCE hInstance,
    _In_opt_ HINSTANCE hPrevInstance,
    _In_ LPSTR lpCmdLine,
    _In_ int nCmdShow)
{
    (void)nCmdShow;
    (void)hPrevInstance;

    // 晴空：工作目录换到 exe 所在的目录（拖文件到 exe 上时 Windows 给的工作目录不一定是这里，../assets、../es 会找不到）
    char exePath[MAX_PATH] = {};
    if (GetModuleFileNameA(nullptr, exePath, MAX_PATH) > 0) {
        std::string dir(exePath);
        const size_t slash = dir.find_last_of("\\/");
        if (slash != std::string::npos) SetCurrentDirectoryA(dir.substr(0, slash).c_str());
    }
    // 命令行第一个参数（拖到 exe 上的 .mr）：去掉引号
    std::string arg = lpCmdLine != nullptr ? lpCmdLine : "";
    while (!arg.empty() && (arg.front() == ' ' || arg.front() == '"')) arg.erase(arg.begin());
    while (!arg.empty() && (arg.back() == ' ' || arg.back() == '"')) arg.pop_back();
    EngineSimApplication::s_qkScript = arg;

    EngineSimApplication application;
    application.initialize((void *)&hInstance, ysContextObject::DeviceAPI::DirectX11);
    application.run();
    application.destroy();

    return 0;
}
