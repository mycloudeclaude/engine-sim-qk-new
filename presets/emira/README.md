# 路特斯 Emira V6（丰田 2GR-FE 3.5 L，60° V6）
- 脚本：所有者提供（文件头写的是 Toyota 2GR-FE V6 as used in the Lotus Emira V6，未署作者）。商用前确认来源 / 作者授权。
- 用 0.1.14a 写法（`run(...)`、`generic_cylinder_head`），本仓库的兼容层能直接跑；冲击响应用的是官方库里的 `mild_exhaust_0_reverb`，不缺文件。
- 和图形版对照：见 AGENTS.md 第二节（一致）。
- 怠速：脚本的 `idle_flow_rate` 是 0，油门全关时发动机自己转不住，图形版里也一样；怠速用油门 0.025（约 780–830 转）。
- 录音：`python3 tools/es-record/record_preset.py presets/emira` → `out/emira/`
