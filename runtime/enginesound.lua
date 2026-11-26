-- 晴空声浪模块（独立模块：以后做成像字体一样、所有场景包都能用的公共资源；现在先放在仪表盘包里）
--
-- 规则（engine-sim-qk/AGENTS.md）：声音必须和 engine-sim 图形版一致。
--   素材是图形版同样的算法录的（自动音量开、44.1 kHz、16 位），这里只做「按转速、油门挑素材、交叉淡化」，
--   不加均衡、压缩、低音、混响。回火（engine-sim 没有）是用户要求的附加音效，可以关。
--
-- 用法：
--   local ES = require("lib/enginesound")
--   local e = ES.new(ctx, ES.bundled("lfa") 或 ES.fromRes(r, "emira"), opts, onReady)   -- 后台一批解码（r313 loadSounds）
--   e:start()                               -- 点火（播起动声，接怠速）
--   每帧 e:update(dt, { rpm =, pedal =, mode = "run" | "idle" | "limiter" | "off", lift = 松油门那一下 })
--   e:dispose()（淡出）→ 0.3 秒后 e:release()（放掉素材，马上退出声音预算）
local M = {}

local function clamp(x, a, b) return x < a and a or (x > b and b or x) end

-- 分段线性插值：tab = {{x, y}, …}
local function interp(tab, x)
    if x <= tab[1][1] then return tab[1][2] end
    for i = 2, #tab do
        local a, b = tab[i - 1], tab[i]
        if x <= b[1] then
            return a[2] + (b[2] - a[2]) * (x - a[1]) / (b[1] - a[1])
        end
    end
    return tab[#tab][2]
end
M.interp = interp

-- 踏板 → (下面那一档的序号, 往上一档走了多少 0–1)
function M.pedalPos(def, pedal)
    local pm = def.pedalMap
    pedal = clamp(pedal, 0, 1)
    for i = 2, #pm do
        local a, b = pm[i - 1], pm[i]
        if pedal <= b[1] then
            local f = (pedal - a[1]) / math.max(1e-9, b[1] - a[1])
            -- 同一段里线性插 w；b 已经是下一段的起点（w = 0）时，等于这一段的终点（w = 1）
            local seg, wA, wB = a[2], a[3], b[3]
            if b[2] ~= seg then wB = 1 end
            return seg + 1, wA + (wB - wA) * f
        end
    end
    return #def.levels - 1, 1
end

-- 扭矩（N·m）：同样按「踏板 → 两档之间」插值
function M.torque(def, rpm, pedal)
    local lo, w = M.pedalPos(def, pedal)
    local ta = interp(def.torque[lo], rpm)
    local tb = interp(def.torque[math.min(#def.levels, lo + 1)], rpm)
    return ta + (tb - ta) * w
end

-- 找车型的素材：src = { def = engine.lua 的表, path = function(文件名) return 能交给 loadSounds 的路径 end, key = }
--   包里自带的（engine/<key>/）：M.bundled("lfa")
--   资源包里的（r313 起；一个资源包可以放几款车，<key>/engine.lua + <key>/*.flac，meta.engine.cars 列出有哪几款）：M.fromRes(r, key)
function M.bundled(key)
    local base = "engine/" .. key .. "/"
    return {key = key, def = require(base .. "engine"), path = function(f) return base .. f end}
end
function M.fromRes(r, key)
    local def = r:require(key .. "/engine")
    return {key = key, def = def, res = r.id, path = function(f) return r:path(key .. "/" .. f) end}
end

-- 建好就返回；素材在后台一批解码（ctx:loadSounds，r313），解完才出声。在那之前 update / start 都只是记下来。
-- onReady(self, err)：解完（或失败）时调
function M.new(ctx, src, opts, onReady)
    opts = opts or {}
    local def = src.def
    local self = setmetatable({ctx = ctx, def = def, id = src.key, pops = opts.pops or "mild", ready = false, bufs = {}}, {__index = M})

    self.out = ctx:createGain()
    self.out.gain.value = 0
    -- 素材的峰值是图形版的满幅（16 位削顶）；车机输出口有 -0.5 dBFS 的峰值限幅器，
    -- 先降 0.5 dB，让限幅器碰不到单段素材（否则每个尖峰都被它压一下，和图形版不一样）
    self.level = ctx:createGain()
    self.level.gain.value = 0.944
    self.out:connect(self.level)
    self.level:connect(opts.destination or ctx.destination)

    -- 回火（附加音效，engine-sim 没有）：带通噪声的短脉冲，接在总输出上
    local n = math.floor(ctx.sampleRate * 1.5)
    self.noise = ctx:createBuffer(1, n, ctx.sampleRate)
    local d = self.noise:getChannelData(0)
    local seed = 20261124
    for i = 1, #d do
        seed = (seed * 1103515245 + 12345) % 2147483648
        d[i] = seed / 1073741824 - 1
    end

    local paths = {}
    for i, L in ipairs(def.layers) do paths[i] = src.path(L.file) end
    local nL = #paths
    paths[nL + 1] = src.path(def.idleLoop)
    paths[nL + 2] = src.path(def.limiterLoop)
    paths[nL + 3] = src.path(def.start)
    self.t0 = performance:now()
    self.batch = ctx:loadSounds(paths, function(bufs, errs)
        self.batch = nil
        if self.released then
            for _, b in pairs(bufs) do if b then b:release() end end
            return
        end
        for i = 1, #paths do if bufs[i] then self.bufs[#self.bufs + 1] = bufs[i] end end
        local k, e = next(errs)
        if k then
            self.err = tostring(e)
            print("DASH sound load failed " .. tostring(paths[k]) .. ": " .. self.err)
            if onReady then onReady(self, self.err) end
            return
        end
        self:build(bufs, nL)
        print(("DASH sound %s ready: %d files in %.0f ms"):format(tostring(src.key), #paths, performance:now() - self.t0))
        if onReady then onReady(self) end
    end)
    self.startUntil = -1
    self.mode = "off"
    return self
end

function M:build(bufs, nL)
    local ctx, def = self.ctx, self.def
    -- 每档油门一个分层播放器（只用 set 0），自己按等功率给增益：同一时刻最多两档在响
    local perLevel = {}
    for i = 1, #def.levels do perLevel[i] = {} end
    for i, L in ipairs(def.layers) do
        local t = perLevel[L.level]
        t[#t + 1] = {buffer = bufs[i], value = L.rpm}
    end
    self.loops = {}
    for i = 1, #def.levels do
        local lp = ctx:createLayeredLoop({layers = perLevel[i]})
        lp.value.value = def.idle
        lp.gain.value = 0
        lp:connect(self.out)
        self.loops[i] = lp
    end
    local function loopSrc(buf)
        local s = ctx:createBufferSource()
        s.buffer = buf
        s.loop = true
        local g = ctx:createGain()
        g.gain.value = 0
        s:connect(g)
        g:connect(self.out)
        return s, g
    end
    self.idleSrc, self.idleG = loopSrc(bufs[nL + 1])
    self.limSrc, self.limG = loopSrc(bufs[nL + 2])
    self.startBuf = bufs[nL + 3]
    local t = ctx.currentTime
    for _, lp in ipairs(self.loops) do lp:start(t) end
    self.idleSrc:start(t)
    self.limSrc:start(t)
    self.ready = true
    if self.wantStart then self.wantStart = nil; self:start() end
end

-- 点火：播起动声（起动机 + 着车），到 startIdleAt 秒时交给怠速循环
function M:start()
    if not self.ready then self.wantStart = true return end
    local ctx = self.ctx
    local t = ctx.currentTime
    local s = ctx:createBufferSource()
    s.buffer = self.startBuf
    local g = ctx:createGain()
    g.gain.value = 1
    s:connect(g)
    g:connect(self.out)
    s:start(t)
    self.startSrc = s
    self.startUntil = t + self.def.startIdleAt
    self.out.gain:cancelScheduledValues(t)
    self.out.gain:setValueAtTime(1, t)
end

function M:starting() return not self.ready or self.ctx.currentTime < self.startUntil end

-- 一下回火：带通噪声，「啪」高、「嘭」低
local function pop(self, t, big, amp)
    local ctx = self.ctx
    local s = ctx:createBufferSource()
    s.buffer = self.noise
    local bp = ctx:createBiquadFilter()
    bp.type = "bandpass"
    bp.frequency.value = big and (160 + math.random() * 120) or (700 + math.random() * 1500)
    bp.Q.value = big and 0.9 or 1.6
    local g = ctx:createGain()
    local dec = big and 0.035 or 0.012
    g.gain:setValueAtTime(0, t)
    g.gain:linearRampToValueAtTime(amp, t + 0.0015)
    g.gain:setTargetAtTime(0, t + 0.003, dec)
    s:connect(bp)
    bp:connect(g)
    g:connect(self.out)
    s:start(t, math.random(), dec * 7 + 0.02)
end

-- 松油门：按设置放几下回火（关 / 克制 / 多）
function M:lift(rpm)
    if not self.ready or self.pops == "off" or rpm < 2500 then return end
    local many = self.pops == "many"
    local n = many and math.random(4, 8) or math.random(1, 3)
    local tt = self.ctx.currentTime + 0.06
    for k = 1, n do
        tt = tt + 0.05 + math.random() * (many and 0.18 or 0.3)
        local big = math.random() < (many and 0.25 or 0.1)
        pop(self, tt, big, (big and 0.5 or 0.25) * (many and 1.0 or 0.6) * (0.6 + 0.4 * math.random()))
    end
end

-- 每帧：st.rpm、st.pedal（0–1，图形版的「油门」）、st.mode
--   "run"     分层（按转速、油门）
--   "idle"    怠速循环（自己转的怠速，不是测功机拖着）
--   "limiter" 断油循环（顶到限速器）
--   "off"     渐渐安静（停车静音 / 刹车时选了「渐渐安静」）
function M:update(dt, st)
    if not self.ready then return end
    local ctx, def = self.ctx, self.def
    local t = ctx.currentTime
    local mode = st.mode or "run"
    if self:starting() then mode = "start" end
    local rpm = clamp(st.rpm or def.idle, 300, def.limiter * 1.05)

    for _, lp in ipairs(self.loops) do lp.value:setTargetAtTime(rpm, t, 0.012) end

    local g = {}
    for i = 1, #self.loops do g[i] = 0 end
    local gIdle, gLim = 0, 0
    if mode == "run" then
        local lo, w = M.pedalPos(def, st.pedal or 0)
        g[lo] = math.cos(w * math.pi / 2)
        if lo + 1 <= #g then g[lo + 1] = math.sin(w * math.pi / 2) end
    elseif mode == "idle" then
        gIdle = 1
    elseif mode == "limiter" then
        gLim = 1
    elseif mode == "start" then
        -- 起动声自己在响；这里全部静音
    end
    local tau = 0.025
    for i, lp in ipairs(self.loops) do lp.gain:setTargetAtTime(g[i], t, tau) end
    self.idleG.gain:setTargetAtTime(gIdle, t, 0.06)
    self.limG.gain:setTargetAtTime(gLim, t, 0.03)

    local target = (mode == "off") and 0 or 1
    if mode ~= self.mode then
        if mode == "off" then
            self.out.gain:setTargetAtTime(0, t, st.fade or 0.5)
        elseif self.mode == "off" or self.mode == nil then
            self.out.gain:setTargetAtTime(target, t, 0.08)
        end
        self.mode = mode
    end
end

-- 拆掉：断开所有节点、放掉素材的引用（Lua 回收以后引擎才把解码的声音从预算里退掉）
-- 放掉：断开节点、每份解码好的声音 buf:release()（r313：马上退出声音预算），还在后台解的那批 cancel
function M:release()
    self.released = true
    if self.batch then pcall(function() self.batch:cancel() end); self.batch = nil end
    local function dis(n) if n then pcall(function() n:disconnect() end) end end
    for _, lp in ipairs(self.loops or {}) do dis(lp) end
    dis(self.idleSrc); dis(self.idleG); dis(self.limSrc); dis(self.limG); dis(self.startSrc)
    dis(self.out); dis(self.level)
    for _, b in ipairs(self.bufs or {}) do pcall(function() b:release() end) end
    self.bufs, self.loops, self.idleSrc, self.limSrc, self.startSrc, self.startBuf, self.noise = {}, nil, nil, nil, nil, nil, nil
    self.idleG, self.limG, self.out, self.level = nil, nil, nil, nil
    self.ready = false
end

-- 淡出、停掉（之后 0.3 秒再 release）
function M:dispose()
    if not self.out then return end
    local t = self.ctx.currentTime
    self.out.gain:setTargetAtTime(0, t, 0.05)
    local function stop(s) if s then pcall(function() s:stop(t + 0.25) end) end end
    for _, lp in ipairs(self.loops or {}) do stop(lp) end
    stop(self.idleSrc)
    stop(self.limSrc)
    stop(self.startSrc)
end

return M
