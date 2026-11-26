// es-record：晴空的 engine-sim 命令行录音工具（不开窗口、不要声卡，Linux / Windows 都能跑）
//
//   es-record ENGINE.mr bench [秒数]
//       实测这台机器上模拟 1 秒声音要多少 CPU 时间（实时倍数）。
//   es-record ENGINE.mr layers 输出目录 [--rpm 800,1500,...] [--secs 3] [--settle 1.5]
//       测功机把转速定住，每个转速录「全油门」和「松油门（测功机拖着转）」两段，
//       写 on_<rpm>.wav / off_<rpm>.wav（44.1 kHz 单声道 float32，不经过自动音量）
//       和 layers.csv（实际平均转速、抖动、响度、扭矩）。
//   es-record ENGINE.mr demo 输出.wav
//       试听用：怠速 → 测功机拉着全油门从怠速升到红线 → 松油门回落。
//
// 通用参数：--es 路径（引擎库 es/ 所在目录，默认在程序旁边和当前目录里找）
//          --freq N（覆盖脚本里的 simulation_frequency）
//          --gain G（输出整体增益，默认 1）
//          --leveler（加上图形版的自动音量：听起来和图形版一样，但各段响度会被拉平）

#include "../../include/engine.h"
#include "../../include/simulator.h"
#include "../../include/units.h"
#include "../../scripting/include/compiler.h"

#include "wav.h"

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <unistd.h>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace {

    struct Options {
        std::string script;
        std::string mode;
        std::string out;
        std::string esPath;
        std::vector<double> rpms;
        std::vector<double> thrs;   // 油门档位（踏板 0–1）；不给 = 全油门 + 松油门
        double secs = 3.0;
        double settle = 1.5;
        double benchSecs = 5.0;
        double freq = 0;
        double gain = 1.0;
        bool leveler = false;
        bool cold = false;      // --cold：不预先起动（free 模式录起动声用：从静止开始按起动机）
    };

    std::vector<double> parseList(const std::string &s) {
        std::vector<double> v;
        std::stringstream ss(s);
        std::string item;
        while (std::getline(ss, item, ',')) {
            if (!item.empty()) v.push_back(std::atof(item.c_str()));
        }
        return v;
    }

    void usage() {
        std::fprintf(stderr,
            "es-record ENGINE.mr bench [秒]\n"
            "es-record ENGINE.mr layers 输出目录 [--rpm a,b,c] [--secs 3] [--settle 1.5]\n"
            "es-record ENGINE.mr demo 输出.wav\n"
            "  通用：--es 目录  --freq 模拟频率  --gain 增益\n");
    }

    // 跑一台引擎：编译脚本、建模拟器、按帧推进、把声音收进来
    class Rig {
    public:
        Engine *engine = nullptr;
        Vehicle *vehicle = nullptr;
        Transmission *transmission = nullptr;
        Simulator *sim = nullptr;
        double frameDt = 1.0 / 60.0;
        double stepAcc = 0;
        double gain = 1.0;
        bool leveler = false;
        bool usedDynoStart = false;
        std::vector<float> tmp;

        bool load(const Options &o) {
            es_script::Compiler compiler;
            compiler.initialize();
            if (!o.esPath.empty()) compiler.addSearchPath(o.esPath);
            // Windows 上存的脚本是 CRLF 换行；Linux 上脚本解析器不认 \r（图形版在 Windows 上读文件时会自动换掉）。
            // 有 \r 就在同一个目录写一份只有 LF 的副本去编译（相对 import 照样能找到）
            std::string script = o.script;
            std::string lfCopy;
            {
                std::ifstream in(o.script, std::ios::binary);
                std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
                if (text.find('\r') != std::string::npos) {
                    std::string t;
                    t.reserve(text.size());
                    for (char c : text) if (c != '\r') t.push_back(c);
                    const size_t slash = o.script.find_last_of("/\\");
                    const std::string dir = slash == std::string::npos ? "" : o.script.substr(0, slash + 1);
                    const std::string base = slash == std::string::npos ? o.script : o.script.substr(slash + 1);
                    // 进程号进文件名：几路并行录同一台时不会互相删掉对方的副本
                    lfCopy = dir + ".qk_lf_" + std::to_string((long long)getpid()) + "_" + base;
                    std::ofstream out(lfCopy, std::ios::binary);
                    out << t;
                    script = lfCopy;
                }
            }
            const bool ok = compiler.compile(script.c_str());
            if (!lfCopy.empty()) std::remove(lfCopy.c_str());
            if (!ok) {
                std::ifstream log("error_log.log");
                std::cerr << "脚本编译失败：" << o.script << "\n" << log.rdbuf() << "\n";
                compiler.destroy();
                return false;
            }
            const es_script::Compiler::Output output = compiler.execute();
            engine = output.engine;
            vehicle = output.vehicle;
            transmission = output.transmission;
            compiler.destroy();

            if (engine == nullptr) {
                std::cerr << "脚本里没有 set_engine / run\n";
                return false;
            }
            if (vehicle == nullptr) {
                Vehicle::Parameters vp;
                vp.mass = units::mass(1597, units::kg);
                vp.diffRatio = 3.42;
                vp.tireRadius = units::distance(10, units::inch);
                vp.dragCoefficient = 0.25;
                vp.crossSectionArea = units::distance(6.0, units::foot) * units::distance(6.0, units::foot);
                vp.rollingResistance = 2000.0;
                vehicle = new Vehicle;
                vehicle->initialize(vp);
            }
            if (transmission == nullptr) {
                static const double ratios[] = { 2.97, 2.07, 1.43, 1.00, 0.84, 0.56 };
                Transmission::Parameters tp;
                tp.GearCount = 6;
                tp.GearRatios = ratios;
                tp.MaxClutchTorque = units::torque(1000.0, units::ft_lb);
                transmission = new Transmission;
                transmission->initialize(tp);
            }

            sim = engine->createSimulator(vehicle, transmission);
            engine->calculateDisplacement();
            sim->setSimulationFrequency((int)(o.freq > 0 ? o.freq : engine->getSimulationFrequency()));

            Synthesizer::AudioParameters ap = sim->synthesizer().getAudioParameters();
            ap.inputSampleNoise = static_cast<float>(engine->getInitialJitter());
            ap.airNoise = static_cast<float>(engine->getInitialNoise());
            ap.dF_F_mix = static_cast<float>(engine->getInitialHighFrequencyGain());
            ap.convolution = static_cast<float>(engine->getConvolution());
            sim->synthesizer().setAudioParameters(ap);

            for (int i = 0; i < engine->getExhaustSystemCount(); ++i) {
                ImpulseResponse *ir = engine->getExhaustSystem(i)->getImpulseResponse();
                std::vector<int16_t> data;
                std::string irFile = ir->getFilename();
                if (!qk::readWavMono16(irFile, data) || data.empty()) {
                    // 社区预设引用了库里没有的冲击响应：退回同一个库里的 smooth_39
                    const size_t slash = irFile.find_last_of("/\\");
                    const std::string dir = slash == std::string::npos ? "" : irFile.substr(0, slash);
                    const std::string fallback = dir + "/../smooth/smooth_39.wav";
                    if (qk::readWavMono16(fallback, data) && !data.empty()) {
                        std::cerr << "没有冲击响应文件 " << irFile << "，用 smooth_39 代替（声音的「排气管染色」会不一样）\n";
                    }
                }
                if (data.empty()) {
                    std::cerr << "读不到冲击响应：" << ir->getFilename() << "（用一个脉冲代替：没有排气管的「染色」）\n";
                    data.assign(64, 0);
                    data[0] = 32767;
                }
                sim->synthesizer().initializeImpulseResponse(
                    data.data(), (unsigned int)data.size(), (float)ir->getVolume(), i);
            }

            gain = o.gain;
            leveler = o.leveler;
            tmp.resize(1 << 16);

            engine->getIgnitionModule()->m_enabled = true;

            // 先用起动机按正方向带起来再上测功机：测功机只看当前转向，
            // 车停着（转速 0）时直接定转速会把发动机往反方向拖（进气歧管被打成几个大气压）。
            setThrottle(0.0);
            if (std::getenv("QK_REST")) {
                // 诊断：和图形版刚载入一样（没按起动机、点火看 QK_REST=ign / off），停着推几帧，打出每帧用时
                engine->getIgnitionModule()->m_enabled = std::string(std::getenv("QK_REST")) == "ign";
                for (int i = 0; i < 20; ++i) {
                    const auto t0 = std::chrono::steady_clock::now();
                    frame(nullptr);
                    std::fprintf(stderr, "rest frame %d: %.1f ms rpm %.1f\n", i,
                        std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count(), rpm());
                }
                return false;
            }
            if (o.cold) return true;
            sim->m_starterMotor.m_enabled = true;
            const double crankSecs = std::getenv("QK_CRANK_SECS") ? std::atof(std::getenv("QK_CRANK_SECS")) : 4.0;
            for (int i = 0; i < (int)(60 * crankSecs) && rpm() < 400; ++i) {
                frame(nullptr);
                trace("crank");
            }
            sim->m_starterMotor.m_enabled = false;
            if (rpm() < 400) {
                // 起动机扭矩太小、卡在压缩上（有的社区脚本是这样，例如 G63 V12）：
                // 和图形版里按 D 用测功机把发动机带起来一样——先让起动机转出正方向，再上测功机拉到怠速以上，然后松开
                std::cerr << "起动机带不起来（" << rpm() << " 转），改用测功机带\n";
                usedDynoStart = true;
                sim->m_starterMotor.m_enabled = true;
                for (int i = 0; i < 60 * 4 && fwdRpm() < 5; ++i) frame(nullptr);
                setDyno(800);
                for (int i = 0; i < 90; ++i) { frame(nullptr); trace("dyno-start"); }
                setDyno(0);
                sim->m_starterMotor.m_enabled = false;
                for (int i = 0; i < 30; ++i) { frame(nullptr); trace("dyno-start"); }
            }
            if (rpm() < 100) {
                std::cerr << "起动机带不起来（转速 " << rpm() << "）\n";
                return false;
            }
            return true;
        }

        // 推进一帧，把这一帧算出来的声音追加到 out（可以为空 = 丢掉）
        void frame(std::vector<float> *out) {
            stepAcc += frameDt * sim->getSimulationFrequency();
            const int steps = (int)stepAcc;
            stepAcc -= steps;
            sim->startFrameFixed(steps);
            while (sim->simulateStep()) { /* void */ }
            sim->endFrame();
            int n;
            while ((n = sim->synthesizer().renderOffline(tmp.data(), (int)tmp.size(), leveler)) > 0) {
                if (out != nullptr) {
                    for (int i = 0; i < n; ++i) out->push_back(tmp[i] * (float)gain);
                }
            }
        }

        void setDyno(double rpm) {
            sim->m_dyno.m_enabled = rpm > 0;
            sim->m_dyno.m_hold = rpm > 0;
            sim->m_dyno.m_rotationSpeed = units::rpm(rpm);
        }

        void setThrottle(double t) {
            engine->setSpeedControl(t);
        }

        double rpm() const { return engine->getRpm(); }
        // 正转（起动机转的方向，曲轴角速度为负）
        double fwdRpm() const { return -units::toRpm(engine->getCrankshaft(0)->m_body.v_theta); }

        // 调试：QK_TRACE=1 时每 0.25 秒打一行状态
        int traceN = 0;
        void trace(const char *tag) {
            static const char *env = std::getenv("QK_TRACE");
            static const int every = env != nullptr && std::atoi(env) > 1 ? std::atoi(env) : 15;   // QK_TRACE=N：每 N 帧一行
            if (env == nullptr || (traceN++ % every) != 0) return;
            std::printf("[%s] t=%.2f rpm=%.0f thr=%.2f map=%.1f kPa dyno=%.0f Nm\n", tag, traceN / 60.0,
                rpm(), engine->getThrottle(), engine->getManifoldPressure() / 1000.0, sim->getFilteredDynoTorque());
        }
    };

    double rmsDb(const std::vector<float> &s, size_t from = 0) {
        double acc = 0;
        size_t n = 0;
        for (size_t i = from; i < s.size(); ++i) {
            acc += (double)s[i] * s[i];
            ++n;
        }
        if (n == 0 || acc <= 0) return -200;
        return 10 * std::log10(acc / n);
    }

    int runBench(const Options &o) {
        Rig rig;
        if (!rig.load(o)) return 1;
        rig.setDyno(3000);
        rig.setThrottle(1.0);
        for (int i = 0; i < 60; ++i) rig.frame(nullptr);  // 先热身 1 秒

        std::vector<float> audio;
        const int frames = (int)std::round(o.benchSecs * 60);
        const auto t0 = std::chrono::steady_clock::now();
        for (int i = 0; i < frames; ++i) rig.frame(&audio);
        const auto t1 = std::chrono::steady_clock::now();
        const double wall = std::chrono::duration<double>(t1 - t0).count();
        const double simulated = frames / 60.0;

        std::printf("引擎：%s\n", rig.engine->getName().c_str());
        std::printf("气缸 %d，排气系统 %d，模拟频率 %d Hz\n",
            rig.engine->getCylinderCount(), rig.engine->getExhaustSystemCount(), rig.sim->getSimulationFrequency());
        std::printf("模拟 %.1f 秒声音用了 %.2f 秒 CPU（单线程）→ 实时倍数 %.2fx（>1 才能实时）\n",
            simulated, wall, simulated / wall);
        std::printf("每个物理步 %.1f 微秒；转速 %.0f rpm；声音 %zu 样本\n",
            wall / (simulated * rig.sim->getSimulationFrequency()) * 1e6, rig.rpm(), audio.size());
        return 0;
    }

    int runLayers(const Options &o) {
        Rig rig;
        if (!rig.load(o)) return 1;

        std::vector<double> rpms = o.rpms;
        if (rpms.empty()) {
            // 默认：怠速附近到红线，按比例取 10 个点（相邻两点差 ~25%，播放时变调不超过 ±12%）
            const double redline = units::toRpm(rig.engine->getRedline());
            const double lo = 800;
            const int count = 10;
            for (int i = 0; i < count; ++i) {
                const double r = lo * std::pow(redline / lo, i / (double)(count - 1));
                rpms.push_back(std::round(r / 50) * 50);
            }
        }

        std::string csvPath = o.out + "/layers.csv";
        std::ofstream csv(csvPath);
        csv << "file,set,throttle,target_rpm,mean_rpm,rpm_jitter,rms_db,samples,torque_nm\n";
        const bool custom = !o.thrs.empty();
        const std::vector<double> thrs = custom ? o.thrs : std::vector<double>{ 1.0, 0.0 };

        for (double target : rpms) {
            for (int set = 0; set < (int)thrs.size(); ++set) {
                const double throttle = thrs[set];
                rig.setDyno(target);
                rig.setThrottle(throttle);
                for (int i = 0; i < (int)std::round(o.settle * 60); ++i) rig.frame(nullptr);

                std::vector<float> audio;
                double sum = 0, sum2 = 0, torque = 0;
                const int frames = (int)std::round(o.secs * 60);
                for (int i = 0; i < frames; ++i) {
                    rig.frame(&audio);
                    const double r = rig.rpm();
                    torque += rig.sim->getFilteredDynoTorque();
                    sum += r;
                    sum2 += r * r;
                }
                const double mean = sum / frames;
                const double jitter = std::sqrt(std::max(0.0, sum2 / frames - mean * mean));

                char name[64];
                if (custom) std::snprintf(name, sizeof(name), "t%03d_%d.wav", (int)std::lround(throttle * 100), (int)target);
                else std::snprintf(name, sizeof(name), "%s_%d.wav", set == 0 ? "on" : "off", (int)target);
                qk::writeWavFloat(o.out + "/" + name, audio, 44100);
                csv << name << "," << set << "," << throttle << "," << target << "," << mean << "," << jitter << ","
                    << rmsDb(audio) << "," << audio.size() << "," << torque / frames << "\n";
                std::printf("%-14s 目标 %5.0f rpm  实际 %7.1f ± %5.1f  响度 %6.1f dB\n",
                    name, target, mean, jitter, rmsDb(audio));
                std::fflush(stdout);
            }
        }
        std::printf("写好了：%s\n", csvPath.c_str());
        return 0;
    }

    // 调试：probe 转速 油门 秒数（转速 0 = 不用测功机，先用起动机带起来）
    int runProbe(const Options &o, double rpm, double thr, double secs) {
        Rig rig;
        if (!rig.load(o)) return 1;
        if (rpm > 0) rig.setDyno(rpm);
        else rig.sim->m_starterMotor.m_enabled = true;
        rig.setThrottle(thr);
        for (int i = 0; i < (int)(secs * 60); ++i) {
            if (rpm <= 0 && rig.rpm() > 500) rig.sim->m_starterMotor.m_enabled = false;
            rig.frame(nullptr);
            rig.trace("probe");
        }
        return 0;
    }

    // 和图形版一样的「空挡自由转」：怠速 secs1 秒 → 油门 thr 保持 secs2 秒 → 松开 secs3 秒（不用测功机）
    int runFree(const Options &o, double thr, double s1, double s2, double s3) {
        Rig rig;
        if (!rig.load(o)) return 1;
        std::vector<float> audio;
        if (o.cold) {
            // 从静止起动（和图形版一样：按住 S，油门放在怠速油门上），着车（> 400 转）就松开起动机；最多 s1 秒
            rig.setThrottle(thr < 0.1 ? thr : 0.0);
            rig.sim->m_starterMotor.m_enabled = true;
            bool dyno = false;
            int dynoFrames = 0, caught = 0;
            for (int i = 0; i < (int)(s1 * 60); ++i) {
                rig.frame(&audio);
                rig.trace("idle");
                caught = rig.rpm() >= 400 ? caught + 1 : 0;      // 连续 0.25 秒在 400 转以上才算着车
                if (!dyno && i > 12 && caught >= 15) break;
                // 起动机扭矩太小、卡在压缩上（例如 G63 V12）：趁还在正转，像图形版按 D 一样用测功机带到 800 转
                if (!dyno && i > 18 && rig.fwdRpm() > 3 && rig.rpm() < 150) {   // 必须是正转时上测功机，反弹倒转时上会把发动机反着拖
                    std::cerr << "起动机带不起来（" << rig.rpm() << " 转），改用测功机带\n";
                    rig.setDyno(800);
                    dyno = true;
                }
                if (dyno && ++dynoFrames >= 90) break;
            }
            if (dyno) rig.setDyno(0);
        }
        else {
            rig.setThrottle(0.0);
            rig.sim->m_starterMotor.m_enabled = true;   // 和图形版按住 S 一样：怠速段起动机一直带着
            for (int i = 0; i < (int)(s1 * 60); ++i) { rig.frame(&audio); rig.trace("idle"); }
        }
        rig.sim->m_starterMotor.m_enabled = false;
        rig.setThrottle(thr);
        for (int i = 0; i < (int)(s2 * 60); ++i) { rig.frame(&audio); rig.trace("thr"); }
        rig.setThrottle(0.0);
        for (int i = 0; i < (int)(s3 * 60); ++i) { rig.frame(&audio); rig.trace("lift"); }
        qk::writeWavFloat(o.out, audio, 44100);
        return 0;
    }

    int runDemo(const Options &o) {
        Rig rig;
        if (!rig.load(o)) return 1;
        const double redline = units::toRpm(rig.engine->getRedline());
        const double idle = 900;
        std::vector<float> audio;

        // 0–2 秒：测功机定在怠速、松油门
        rig.setDyno(idle);
        rig.setThrottle(0.0);
        for (int i = 0; i < 60; ++i) rig.frame(nullptr);
        for (int i = 0; i < 120; ++i) { rig.frame(&audio); rig.trace("idle"); }
        // 2–8 秒：全油门，测功机从怠速拉到红线
        rig.setThrottle(1.0);
        for (int i = 0; i < 360; ++i) {
            rig.setDyno(idle + (redline * 0.97 - idle) * (i / 359.0));
            rig.frame(&audio);
            rig.trace("wot");
        }
        // 8–12 秒：松油门，转速回落
        rig.setThrottle(0.0);
        for (int i = 0; i < 240; ++i) {
            const double x = i / 239.0;
            rig.setDyno(redline * 0.97 + (idle * 1.5 - redline * 0.97) * x);
            rig.frame(&audio);
            rig.trace("lift");
        }
        qk::writeWavFloat(o.out, audio, 44100);
        std::printf("写好了：%s（%.1f 秒）\n", o.out.c_str(), audio.size() / 44100.0);
        return 0;
    }

} /* namespace */

int main(int argc, char **argv) {
    if (argc < 3) {
        usage();
        return 2;
    }
    Options o;
    o.script = argv[1];
    o.mode = argv[2];
    int i = 3;
    if ((o.mode == "layers" || o.mode == "demo") && argc > 3) o.out = argv[i++];
    if (o.mode == "probe") i = 6;
    if (o.mode == "free") i = 8;
    if (o.mode == "bench" && argc > 3 && argv[3][0] != '-') o.benchSecs = std::atof(argv[i++]);
    for (; i < argc; ++i) {
        const std::string a = argv[i];
        auto next = [&]() -> std::string { return i + 1 < argc ? argv[++i] : ""; };
        if (a == "--rpm") o.rpms = parseList(next());
        else if (a == "--thr") o.thrs = parseList(next());
        else if (a == "--secs") o.secs = std::atof(next().c_str());
        else if (a == "--settle") o.settle = std::atof(next().c_str());
        else if (a == "--es") o.esPath = next();
        else if (a == "--freq") o.freq = std::atof(next().c_str());
        else if (a == "--gain") o.gain = std::atof(next().c_str());
        else if (a == "--leveler") o.leveler = true;
        else if (a == "--cold") o.cold = true;
        else {
            usage();
            return 2;
        }
    }

    if (o.mode == "bench") return runBench(o);
    if (o.mode == "free" && argc >= 8) {
        Options p = o;
        p.out = argv[3];
        return runFree(p, std::atof(argv[4]), std::atof(argv[5]), std::atof(argv[6]), std::atof(argv[7]));
    }
    if (o.mode == "probe" && argc >= 6) {
        Options p = o;
        return runProbe(p, std::atof(argv[3]), std::atof(argv[4]), std::atof(argv[5]));
    }
    if (o.mode == "layers" && !o.out.empty()) return runLayers(o);
    if (o.mode == "demo" && !o.out.empty()) return runDemo(o);
    usage();
    return 2;
}
