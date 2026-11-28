cmake_minimum_required(VERSION 3.15)
# 静态 C++ 运行库：社区版 bin 里带的是老的 msvcp140.dll，新编译器的 std::mutex 配老 dll 会崩（mtx_do_lock 空指针）
cmake_policy(SET CMP0091 NEW)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded")
project(qk_dsound CXX)
add_library(dsound SHARED dsound_proxy.cpp dsound.def)
set_target_properties(dsound PROPERTIES OUTPUT_NAME dsound)
target_compile_definitions(dsound PRIVATE UNICODE _UNICODE)
target_link_libraries(dsound PRIVATE dxguid winmm psapi)
