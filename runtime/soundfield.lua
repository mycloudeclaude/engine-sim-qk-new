-- 声场：把 engine-sim 的单声道引擎声，变成坐在车里听到的样子（附加处理，图形版没有；「原声」= 和图形版一样直通）。
--
-- 坐在车里，引擎声是这样进耳朵的：
--   1. 低频（发火的基频，几十到一百多 Hz）主要经过悬置、车身、地板、座椅传进来，听不出方向、是「包着人」的
--      → 低频分出来，左右（多声道时前后左右）完全一样地放。
--   2. 中高频隔着防火墙 / 后隔板从空气传进来，频率越高挡得越多 → 一个低通（「闷度」）。
--   3. 两只耳朵听到的不一样（车厢里到处反射）才有空间感；左右一模一样的信号人脑会放在正中间、贴着脸
--      → 中高频左右各过一串不同的全通滤波 + 不到 1 毫秒的延迟（「宽度」），声音从中间散开。
--   4. 车厢是个很小的房间：一个很短的混响（「车厢混响」「混响长度」）。
--   5. 多声道车机（4 / 6 / 8 声道）：中高频按发动机位置偏到前排或后排喇叭（前置 / 中置 / 后置）；两声道车机只有左右，前后归功放的前后衡。
-- 全部实时可调（setTargetAtTime 平滑，改参数不会咔嗒）；混响长度改了才重新生成脉冲响应。
local M = {}
M.__index = M

M.PRESETS = {
    cabin   = {xover = 120, lp = 2800,  width = 0.8,  rev = 0.22, revLen = 0.18, low = 0},
    outside = {xover = 120, lp = 20000, width = 0.4, rev = 0.06, revLen = 0.12, low = 0},
}

local function clamp(x, a, b) return x < a and a or (x > b and b or x) end

-- 车厢的脉冲响应：几条早期反射（2–8 毫秒，左右不同）+ 指数衰减的噪声尾巴（越往后越闷），两声道互不相关
local function makeIR(ctx, len)
    local sr = ctx.sampleRate
    local n = math.max(64, math.floor(sr * len))
    local buf = ctx:createBuffer(2, n, sr)
    local taps = {{0.0021, 0.7, 0.0037, -0.5, 0.0059, 0.4, 0.0081, -0.3},
                  {0.0026, 0.7, 0.0043, -0.5, 0.0052, 0.4, 0.0074, -0.3}}
    local seed = 12345
    local function rnd()
        seed = (seed * 1103515245 + 12345) % 2147483648
        return seed / 1073741824 - 1
    end
    for ch = 0, 1 do
        local d = buf:getChannelData(ch)
        local lp = 0
        for i = 0, n - 1 do
            local t = i / sr
            local env = math.exp(-6.9 * t / len)                     -- len 秒衰减 60 dB
            local a = clamp(0.15 + 0.7 * (1 - t / len), 0.15, 0.85)    -- 尾巴越来越闷
            lp = lp + (rnd() - lp) * a
            d[i] = lp * env * 0.5
        end
        local tp = taps[ch + 1]
        for k = 1, #tp, 2 do
            local i = math.floor(tp[k] * sr)
            if i < n then d[i] = d[i] + tp[k + 1] end
        end
    end
    return buf
end

function M.new(ctx)
    local self = setmetatable({ctx = ctx}, M)
    local nch = 2
    pcall(function() nch = ctx.destination.maxChannelCount or 2 end)
    nch = (nch >= 8 and 8) or (nch >= 6 and 6) or (nch >= 4 and 4) or 2
    self.nch = nch
    -- 喇叭编号（照安卓）：4 = 前左 前右 后左 后右；6 = 前左 前右 中 低音 后左 后右；8 = 6 + 侧左 侧右
    local FL, FR = 0, 1
    local RL, RR
    if nch == 4 then RL, RR = 2, 3 elseif nch >= 6 then RL, RR = 4, 5 end
    self.rearPair = RL ~= nil

    self.input = ctx:createGain()
    -- 原声：直通（和以前、和图形版一样：单声道进前左前右）
    self.rawG = ctx:createGain()
    self.input:connect(self.rawG)
    self.rawG:connect(ctx.destination)

    self.merger = ctx:createChannelMerger(nch)
    self.fieldG = ctx:createGain()
    self.merger:connect(self.fieldG)
    self.fieldG:connect(ctx.destination)

    local function bq(type, f, q)
        local b = ctx:createBiquadFilter()
        b.type = type; b.frequency.value = f; b.Q.value = q or 0.7071
        return b
    end
    local function gain(v) local g = ctx:createGain(); g.gain.value = v or 1; return g end
    local function chain(first, ...)
        local prev = first
        for _, n in ipairs({...}) do prev:connect(n); prev = n end
        return prev
    end

    -- 1. 低频：两级低通（24 dB/倍频程）→ 所有主喇叭一样
    self.lp1, self.lp2 = bq("lowpass", 120), bq("lowpass", 120)
    self.lowG = gain(1)
    chain(self.input, self.lp1, self.lp2, self.lowG)
    local spk = self.rearPair and {FL, FR, RL, RR} or {FL, FR}
    self.lowPer = gain(1 / math.sqrt(#spk / 2))
    self.lowG:connect(self.lowPer)
    for _, k in ipairs(spk) do self.lowPer:connect(self.merger, 0, k) end

    -- 2. 中高频：两级高通 → 隔板低通 → 中频总线
    self.hp1, self.hp2 = bq("highpass", 120), bq("highpass", 120)
    self.wall = bq("lowpass", 2800, 0.6)
    self.mid = gain(1)
    chain(self.input, self.hp1, self.hp2, self.wall, self.mid)

    -- 3. 左右去相关：直达（左右一样）+ 各自一串全通 + 极短延迟
    self.dry = gain(0.55)
    self.mid:connect(self.dry)
    -- 左右各 6 个全通、频率互相错开（Q 1.6）：同一个频率左右的相位差不一样，左右就不相关了；实测 120–400 Hz 相关 0.3、1.5 k 以上 0.2
    local function decor(fs, delay)
        local first = bq("allpass", fs[1], 1.6)
        local prev = first
        for i = 2, #fs do local a = bq("allpass", fs[i], 1.6); prev:connect(a); prev = a end
        local dl = ctx:createDelay(0.01)
        dl.delayTime.value = delay
        prev:connect(dl)
        local g = gain(0.89)
        dl:connect(g)
        self.mid:connect(first)
        return g
    end
    self.decL = decor({150, 300, 560, 900, 1400, 2600}, 0.0003)
    self.decR = decor({210, 420, 720, 1150, 1900, 3400}, 0.0011)

    -- 前后：中高频按发动机位置分到前排 / 后排
    self.midF, self.midR = gain(1), gain(0)
    local Lsum, Rsum = gain(1), gain(1)
    self.dry:connect(Lsum); self.dry:connect(Rsum)
    self.decL:connect(Lsum); self.decR:connect(Rsum)
    self.LF, self.RF = gain(1), gain(1)
    Lsum:connect(self.LF); Rsum:connect(self.RF)
    self.LF:connect(self.merger, 0, FL); self.RF:connect(self.merger, 0, FR)
    self.LR, self.RR_ = gain(0), gain(0)
    if self.rearPair then
        Lsum:connect(self.LR); Rsum:connect(self.RR_)
        self.LR:connect(self.merger, 0, RL); self.RR_:connect(self.merger, 0, RR)
    end

    -- 4. 车厢混响（立体声脉冲响应，左右不相关）
    self.conv = ctx:createConvolver()
    self.revLen = 0.18
    self.conv.buffer = makeIR(ctx, self.revLen)
    self.revG = gain(0.22)
    local split = ctx:createChannelSplitter(2)
    self.mid:connect(self.revG)      -- 只给中高频加混响（低频在车厢里本来就左右一样）
    self.revG:connect(self.conv)
    self.conv:connect(split)
    for _, k in ipairs(self.rearPair and {FL, RL} or {FL}) do split:connect(self.merger, 0, k) end
    for _, k in ipairs(self.rearPair and {FR, RR} or {FR}) do split:connect(self.merger, 1, k) end

    self.mode = "raw"
    self:set({mode = "cabin"})
    return self
end

local function to(param, v, ctx, tau)
    param:setTargetAtTime(v, ctx.currentTime, tau or 0.05)
end

-- p：mode（raw 原声 / cabin 车内 / outside 车外 / custom 自定义）、layout（front / mid / rear，引擎给的）、
-- 自定义时的 xover lp width rev revLen low（dB）、pos（auto / front / mid / rear）
function M:set(p)
    local ctx = self.ctx
    for k, v in pairs(p) do self[k] = v end
    local mode = self.mode or "cabin"
    if mode == "raw" then
        to(self.rawG.gain, 1, ctx); to(self.fieldG.gain, 0, ctx)
        return
    end
    to(self.rawG.gain, 0, ctx); to(self.fieldG.gain, 0.92, ctx)   -- 左右去相关后峰值约高 2 dB，让出一点
    local q = M.PRESETS[mode] or {
        xover = tonumber(self.xover) or 120, lp = tonumber(self.lp) or 2800, width = tonumber(self.width) or 0.8,
        rev = tonumber(self.rev) or 0.22, revLen = tonumber(self.revLenC) or 0.18, low = tonumber(self.low) or 0,
    }
    local xo = clamp(q.xover, 40, 400)
    for _, b in ipairs({self.lp1, self.lp2, self.hp1, self.hp2}) do to(b.frequency, xo, ctx) end
    to(self.wall.frequency, clamp(q.lp, 500, 20000), ctx)
    to(self.lowG.gain, 10 ^ ((q.low or 0) / 20), ctx)
    local w = clamp(q.width, 0, 1)
    to(self.dry.gain, math.sqrt(1 - w), ctx)
    local dw = math.sqrt(w)
    to(self.decL.gain, dw, ctx); to(self.decR.gain, dw, ctx)
    to(self.revG.gain, clamp(q.rev, 0, 1), ctx)
    local len = clamp(q.revLen, 0.05, 0.6)
    if math.abs(len - self.revLen) > 0.005 then
        self.revLen = len
        self.conv.buffer = makeIR(ctx, len)
    end
    -- 前后（只有多声道车机有后排喇叭）
    local pos = (self.pos and self.pos ~= "auto") and self.pos or (self.layout or "front")
    local f, r = 1, 0.35
    if pos == "mid" then f, r = 0.55, 1 elseif pos == "rear" then f, r = 0.35, 1 end
    if not self.rearPair then f, r = 1, 0 end
    local n = math.sqrt(f * f + r * r)
    to(self.LF.gain, f / n, ctx); to(self.RF.gain, f / n, ctx)
    to(self.LR.gain, r / n, ctx); to(self.RR_.gain, r / n, ctx)
end

return M
