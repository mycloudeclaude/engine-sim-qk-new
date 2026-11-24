// 晴空：非 MSVC 编译器（clang / Android NDK）编译 engine-sim 用的兼容定义。
// 由 CMake 用 -include 强制加到每个源文件前面，子模块源码不用改。
#ifndef QK_PORTABILITY_H
#define QK_PORTABILITY_H

#if !defined(_MSC_VER)
#   ifdef __cplusplus
#       include <cstring>
#       include <cstdint>
#       include <cmath>
#       include <algorithm>
#       include <string>
#   endif
#   ifndef __forceinline
#       define __forceinline inline __attribute__((always_inline))
#   endif
#   ifndef __int64
#       define __int64 long long
#   endif
#endif

#endif /* QK_PORTABILITY_H */
