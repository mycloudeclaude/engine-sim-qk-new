# engine-sim-qk：晴空的 engine-sim 分支

> **做引擎声之前先读 `AGENTS.md`**：声音必须和图形版一致（自动音量必须开），哪些事必须先问所有者。

基于 [ange-yaghi/engine-sim](https://github.com/ange-yaghi/engine-sim)（MIT 协议，见 `LICENSE`）。
`main` 分支 = 上游 engine-sim + 晴空的改动（上游原样在 tag 和历史里）。

## 这个分支多了什么

1. **`es-record` 命令行录音工具**（`tools/es-record/`）
   不开窗口、不要声卡、不要 DirectX：读引擎脚本 → 用测功机定住转速 → 直接从合成器里取声音（不经过自动音量），写 WAV。
   Linux 和 Windows 都能编。
2. **兼容 0.1.14a 社区版脚本**（Discord 上分享的 `.mr` 大多是给 0.1.14a 写的）
   - `run(engine:, transmission:, vehicle:)`、`k_32inH2O`、`celcius()`
   - 引擎参数 `convolution`、`max_sle_solver_steps`、`fluid_simulation_steps`（真的生效）；
     `heat_transfer_coefficient`、`block_temperature`（接受，不模拟）
   - 车辆 `max_brake_force`、车身 / 离合器柔性等参数（接受，不模拟：录音用测功机，不影响声音）
   - 排气 `backflow_atmospheric_mixing`（接受，不模拟）
   - 曲轴参数默认值和 0.1.14a 一致
   - 冲击响应库占好了 `smooth_00`–`smooth_99` 的名字：社区预设常引用作者自己加的冲击响应文件，
     把 wav 放进 `es/sound-library/smooth/` 就用它，没有时录音工具退回 `smooth_39` 并提示
   - **不支持**：转子发动机（wankel）
3. **能用 clang 编译**（`include/qk_portability.h`）：原来只能用 MSVC。这也是以后移植到安卓（NDK 用的就是 clang）的第一步。
4. 修了两个只在非 MSVC 编译器上出现的问题：`GasSystem::Mix` 的默认参数、`constants` / `units` 的重复定义。

## 编译

### Linux（只编录音工具）
```
sudo apt-get install clang cmake bison flex libboost-filesystem-dev googletest
git submodule update --init --recursive
CC=clang CXX=clang++ cmake -S . -B build -DES_HEADLESS=ON -DCMAKE_BUILD_TYPE=Release \
    -DFETCHCONTENT_SOURCE_DIR_GOOGLETEST=/usr/src/googletest
make -C build -j es-record
```
（GCC 不行：子模块 piranha 里有类内显式特化，只有 MSVC / clang 接受。）

### Windows
和上游一样用 Visual Studio + CMake 编整个程序；只要录音工具就加 `-DES_HEADLESS=ON`。

## 用法

**一台引擎从脚本到素材一条命令**（按 AGENTS.md 的规则，参数在 `presets/<id>/record.json`）：
```
python3 tools/es-record/record_preset.py presets/emira --es-record build/tools/es-record/es-record
```
下面是它用到的单个命令：

```
# 实测这台机器上模拟 1 秒声音要多少 CPU
es-record 引擎.mr bench 5 --es es/

# 录分层：每个转速 × 每档油门（--thr 0,0.1,1 → t000_800.wav …；不给 --thr = 全油门 on_ + 松油门 off_）
es-record 引擎.mr layers 输出目录 --es es/ --leveler [--rpm 800,1200,...] [--thr 0,0.1,1] [--secs 3] [--settle 1.5]

# 试听：怠速 → 全油门拉到红线 → 松油门回落（12 秒）
es-record 引擎.mr demo 试听.wav --es es/
```

- 剪成循环：`python3 tools/es-record/make_loops.py 录音目录 输出目录 --ogg`
  （整数个工作循环、首尾交叉淡化、循环重采样到 32 kHz、整台引擎统一增益，写 `layers.json`）
- 检查：`python3 tools/es-record/playback_check.py 分层目录 回放.wav` 按车机 `createLayeredLoop` 的规则回放，
  和 `demo` 直接模拟的结果对比（实测包络相关 0.98、平均差 1.5–2 dB）
- 社区脚本（末尾自己调用 `main()` 的）直接给路径；上游自带的 `assets/engines/...` 里的脚本没有调用 `main()`，
  要写一个三行的包装文件：
  ```
  import "engine_sim.mr"
  import "/绝对路径/assets/engines/atg-video-2/07_gm_ls.mr"
  main()
  ```
- `es-record 引擎.mr free 输出.wav 油门 怠速秒 踩油门秒 松开秒`：和图形版一样空挡自由转（怠速段按住起动机）。
- `--leveler`：加上图形版的自动音量（快速峰值跟随，把每一下爆发压到同一个峰值，超出的削顶）。
  图形版里听到的「厚、冲」很大一部分来自它：实测同样油门 0.2 时，峰均比从 14.5 dB 压到 5.7 dB，和图形版录屏的 6.6 dB 一致。
- 输出是 44.1 kHz 单声道 float32，默认**没有自动音量**，所以各段之间的响度差是真实的；同一台引擎的所有分层要用同一个增益做归一化。
- `layers.csv` 记录每段的实际平均转速、转速抖动、响度。
- `QK_TRACE=1` 时打印转速、节气门、进气歧管压力、测功机扭矩。

## 性能（决定能不能直接在车机上跑）
实测（云服务器 Xeon 2.1 GHz 单核，clang -O3）：8 缸、10 kHz 模拟频率 ≈ 1.0 倍实时，也就是吃满一个核；
加 `-ffast-math -march=native` 约 1.8 倍。时间大约一半在气体流动（进排气、燃烧室），一半在刚体约束求解，
另有约 15% 在合成器的直接卷积（每个排气口每个样本 1 万次乘加，可以换成 FFT 卷积）。

## 注意
- 录音前先用起动机按正方向把发动机带起来，再上测功机（`Rig::load` 里做了）。
  测功机只看当前转向，转速为 0 时直接定转速会把发动机往反方向拖，进气歧管被打成几个大气压，声音全是错的。
- 社区预设的版权归作者，商用录音前请征得作者同意并在产品里致谢。
