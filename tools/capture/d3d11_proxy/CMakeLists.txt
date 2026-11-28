cmake_minimum_required(VERSION 3.15)
# 静态 C++ 运行库：社区版 bin 里带的是老的 msvcp140.dll，新编译器的 std::mutex 配老 dll 会崩（mtx_do_lock 空指针）
cmake_policy(SET CMP0091 NEW)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded")
project(qk_d3d11 CXX)
add_library(d3d11 SHARED d3d11_proxy.cpp d3d11.def)
target_link_libraries(d3d11 PRIVATE dxguid)
set_target_properties(d3d11 PROPERTIES OUTPUT_NAME d3d11)
