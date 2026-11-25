# 奔驰 M177 V8
- 脚本：所有者提供的社区预设（文件头：Created by Havok1199, based on the Mercedes-Benz M156 by GearheadLydia）。商用前要作者同意。
- 冲击响应 `smooth_21` / `smooth_22`：在 engine-sim 自带的 `assets/sound-library/smooth/`（MIT，0.1.14a 也带），已拷进 `es/sound-library/smooth/`。
  脚本作者自己改的 `impulse_responses.mr` 里这两个的音量没法知道，我们按库里同一家族（smooth_39）的 0.001；有自动音量，整体音量差别会被拉平，只影响很安静的段（怠速）。
- 怠速：油门 0 自己就能转（约 965 转），和图形版不按键时一样。
- 注意：真 M177 是双涡轮，engine-sim 不模拟涡轮，这里是按自然吸气算的。
- 还没和图形版录音对照（AGENTS.md 第五节第 4 步）。
