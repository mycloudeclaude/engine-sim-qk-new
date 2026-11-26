cmake_minimum_required(VERSION 3.15)
project(qk_d3d11 CXX)
add_library(d3d11 SHARED d3d11_proxy.cpp d3d11.def)
set_target_properties(d3d11 PROPERTIES OUTPUT_NAME d3d11)
