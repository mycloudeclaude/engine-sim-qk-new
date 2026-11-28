# third_party

社区版 engine-sim 0.1.14a（只有 exe，没有源码）**不放进仓库**（2026-11-27：旧仓库所在的 GitHub 账号被暂停，
可能和把第三方 exe 提交进仓库、在 CI 里跑它有关，原因 GitHub 没说）。

「用社区版自动内录」的 CI（`.github/workflows/qk-community-capture.yml`）只能手动触发：
运行时从仓库的 Secret `QK_ES14_URL` 给的地址下载 `engine-sim-v0.1.14a.zip`（所有者自己提供、自己决定放哪里）。
没有这个 Secret 就不跑。
