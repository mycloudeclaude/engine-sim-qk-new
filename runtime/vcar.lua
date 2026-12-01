-- 虚拟车：变速箱 + 转速 + 油门。两种用法：
--   car:stepDrive(dt, 车速 m/s, 纵向加速度 g)    开车：用车机的加速度反推油门（加速度大 → 油门大），车速换算转速
--   car:stepSim(dt, 油门踏板, 刹车踏板)          互动：踏板 → 扭矩 → 加速度 → 车速（整车按脚本里的质量、齿比、风阻）
-- 扭矩用的是 engine-sim 测功机实测的扭矩表（和声音同一次录音），所以「多大油门、什么声音、多快加速」是一套。
local ES = require("lib/enginesound")
local V = {}
V.__index = V

local G = 9.81
local function clamp(x, a, b) return x < a and a or (x > b and b or x) end

function V.new(def)
    local self = setmetatable({}, V)
    self.def = def
    self.car = V.virtualCar(def)
    self.rpm = def.idle
    self.gear = 0            -- 0 = 空挡（停着）
    self.pedal = 0           -- 发动机实际的油门（换挡断油时是 0）
    self.pedalIn = 0         -- 估算 / 踩下的油门
    self.v = 0               -- m/s
    self.shiftT = 0
    self.hold = 0
    self.stopT = 0
    self.mode = "idle"
    self.lifted = false
    self.recentPedal = 0
    self.sens = 1
    self.stopMode = "idle"   -- 停车：mute 静音 / idle 怠速
    self.brakeMode = "lift"  -- 刹车、动能回收：lift 松油门的声音 / quiet 渐渐安静
    self.shiftMode = "sport"   -- 换挡风格：comfort 舒适（巡航在不发抖的最低转速上）/ sport 运动（高 25%）/ track 赛道（高 60%）
    self.coastMode = "cruise"-- 轻微减速（> -0.08 g）：cruise 按巡航的油门 / overrun 拖转（原来的，发动机没在烧，声音像「嚓嚓」的摩擦）
    self.aS = 0
    return self
end

-- 虚拟 8 速自动挡（不用脚本里的齿比：有的是赛车齿比，70 码还在 1 挡）。
-- 只看车速：轻油门时每个挡位管一段车速，转速落在「舒服的巡航转速」F 到 F × Q 之间
-- （F = engine.lua 的 cruise：声音不发抖的最低转速）。1→2 挡 18 码，之后每挡车速 × Q：18 24 33 44 60 81 109 码。
-- 同一个车速永远是同一个挡位（和真的自动挡一样）；油门越深升挡越晚。换挡风格只改换挡点，素材不变。
V.Q = 1.35
V.N = 8
V.UP1 = 18          -- 轻油门 1→2 挡的车速（km/h）
function V.virtualCar(def)
    local c0 = def.car
    local car = {}
    for k, v in pairs(c0) do car[k] = v end
    local span = def.limiter - def.idle
    local F = def.cruise or math.max(def.idle * 1.6, def.idle + 0.2 * span)
    local K1 = F * V.Q / V.UP1                                   -- 1 挡：每 km/h 多少转
    car.gears, car.final = {}, 1
    for g = 1, V.N do
        local K = K1 / V.Q ^ (g - 1)
        car.gears[g] = K * 3.6 * c0.tireR * 2 * math.pi / 60   -- 总传动比（含主减速比）
    end
    car.cruise = F
    return car
end

local STYLE = {comfort = 1, sport = 1.25, track = 1.6}

function V:wheelRpm(v, g)
    local c = self.car
    return v / c.tireR * 60 / (2 * math.pi) * c.gears[g] * c.final
end

function V:roadForce(v)
    local c = self.car
    return c.roll + 0.5 * 1.2 * c.cd * c.area * v * v
end

-- 自动换挡（按车速，像自动挡）：轻油门在 F..F×Q 之间换（F 随换挡风格放大）；油门越深升挡越晚（全油门顶到限速器前一点）；
-- 转速掉到 F 以下且低一挡不会超过升挡点就降挡；中等油门要加速时降一挡；深踩 0.3 秒 kickdown
-- 这个换挡风格下轻油门的转速范围 F … U
function V:band()
    local F = self.car.cruise * (STYLE[self.shiftMode] or 1)
    F = math.min(F, (self.def.limiter * 0.75) / V.Q)
    return F, F * V.Q
end

-- 按车速直接选挡（刚换车型、刚开始算时用：不从 1 挡一挡一挡往上爬，免得一下子超过断油转速）
function V:pickGear(v)
    local _, U = self:band()
    for g = 1, #self.car.gears do
        if self:wheelRpm(v, g) <= U then return g end
    end
    return #self.car.gears
end

-- 换挡要「稳」（所有者 2026-11-28：20、30 码来回时一直换来换去不合理）：
--   1. 升挡点比原来高 12%；轻油门时转速掉到 0.70 F 才降挡（真自动挡也是升得晚、降得更晚：滑行时转速可以低于 F）
--   2. 升挡点用 2 秒平均的油门（加速度换算的油门会跟着路面抖），「踩深了降一挡」用 0.5 秒平均
--   3. 换完 2 秒内不换回去；例外：深踩 kickdown、快到断油转速、转速低于怠速 × 1.35（快停车时一挡一挡降）
--   模拟：20–30 码来回 1 分钟，舒适 10 次 → 0 次，运动 20 次 → 0 次；刹停照样 3→2→1，行车最低转速和原来一样（约 1000）
V.UPX, V.DOWNX, V.DWELL = 1.12, 0.70, 2.0
function V:autoShift(dt)
    local c, d = self.car, self.def
    self.hold = self.hold - dt
    self.pSlow = (self.pSlow or 0) + (self.pedalIn - (self.pSlow or 0)) * math.min(1, dt / 2.0)   -- 定升挡点用（稳）
    self.pMid = (self.pMid or 0) + (self.pedalIn - (self.pMid or 0)) * math.min(1, dt / 0.5)      -- 「踩深了要降挡」用（跟得上）
    if self.gear < 1 or self.shiftT > 0 then return end
    if self.gear < #c.gears and self:wheelRpm(self.v, self.gear) > d.limiter * 0.99 then
        self:shift(self.gear + 1)          -- 车轮已经要把发动机拖过断油转速了：马上升挡，不等 hold
        return
    end
    local p = self.pSlow
    if self.pedalIn > 0.9 then self.deepT = (self.deepT or 0) + dt else self.deepT = 0 end
    local F, U = self:band()
    U = U * V.UPX
    local upAt = U + (d.limiter * 0.96 - U) * clamp((p - 0.15) / 0.5, 0, 1) ^ 1.2
    local r = self:wheelRpm(self.v, self.gear)
    local kick = self.deepT > 0.3 and r < d.limiter * 0.6 and self.gear > 1 and self:wheelRpm(self.v, self.gear - 1) < d.limiter * 0.8
    if kick then
        self:shift(self.gear - 1)
        self.deepT = 0
        return
    end
    -- 快停车 / 拖得太低（转速 < 怠速 × 1.35）：一挡一挡降，换完 0.4 秒就能再降（不等 2 秒）
    if self.gear > 1 and r < d.idle * 1.35 and self.hold < V.DWELL - 0.4 then
        self:shift(self.gear - 1)
        return
    end
    if self.hold > 0 then return end
    if self.gear < #c.gears and r > upAt then
        self:shift(self.gear + 1)
    elseif self.gear > 1 then
        local lower = self:wheelRpm(self.v, self.gear - 1)
        local pm = self.pMid
        local want = pm > 0.28 and r < F + (d.limiter * 0.6 - F) * (pm - 0.28) / 0.72 and lower < upAt * 0.85
        -- 慢下来：转速掉到 0.70 F 以下才降；但不管怎样不低于怠速 × 1.35（快停车时一挡一挡降下来，不在高挡拖着走）
        local floor = math.max(F * V.DOWNX, d.idle * 1.35)
        if (r < floor and lower < upAt * 0.95) or want then
            self:shift(self.gear - 1)
        end
    end
end

function V:shift(g)
    self.gearFrom = self.gear
    self.gear = g
    self.shiftT = self.car.shift
    self.hold = V.DWELL
end

-- 起步：1 挡车轮转速低于「起步转速」时离合器半联动，发动机转速不跟车轮
function V:engineRpmInGear(dt)
    local d = self.def
    local wr = self:wheelRpm(self.v, self.gear)
    if self.gear == 1 then
        -- 起步转速：轻踩到舒服的巡航转速 F 为止；踩过一半才往上加到 怠速 + 33% 转速范围（F1 这种怠速高、转速范围大的，轻踩起步不再一下冲到八九千转）
        local F = self:band()
        local hi = math.max(F, d.idle + 0.33 * (d.limiter - d.idle))
        local launch = d.idle + (F - d.idle) * clamp(self.pedalIn * 2.5, 0, 1) + (hi - F) * clamp((self.pedalIn - 0.5) / 0.5, 0, 1)
        if wr < launch then
            return wr + (launch - wr) * clamp(1 - self.v / 6, 0, 1)
        end
    end
    return math.max(wr, d.idle * 0.95)
end

-- 自由转（空挡、或起步打滑）：I·dω/dt = 扭矩；低于怠速时怠速阀补一点油
function V:freeRev(dt, pedal)
    local d = self.def
    local p = pedal
    if self.rpm < d.idle * 1.05 then
        p = math.max(p, clamp(d.idleThrottle + 0.32 * (d.idle - self.rpm) / d.idle, 0, 0.08))
    end
    if self.rpm >= d.limiter then                        -- 限速器：断油 limiterCut 秒（脚本里的 limiter_duration）
        self.cutT = d.limiterCut or 0.15
        self.lastCut = 0
    end
    if (self.cutT or 0) > 0 then
        self.cutT = self.cutT - dt
        p = 0
    end
    self.lastCut = (self.lastCut or 9) + dt
    local T = ES.torque(d, self.rpm, p)
    local w = self.rpm * math.pi / 30 + T / d.inertia * dt
    self.rpm = clamp(w * 30 / math.pi, d.idle * 0.6, d.limiter * 1.01)
    return p
end

local function smoothPedal(self, target, dt)
    local tau = target > self.pedalIn and 0.03 or 0.08
    self.pedalIn = self.pedalIn + (target - self.pedalIn) * math.min(1, dt / tau)
end

-- 松油门检测（给回火用）：0.4 秒内踩过一半以上、现在收到底
local function liftCheck(self, dt)
    self.recentPedal = math.max(self.pedalIn, self.recentPedal - dt / 0.4)
    if self.recentPedal > 0.5 and self.pedalIn < 0.05 and self.rpm > 2500 then
        self.lifted = true
        self.recentPedal = 0
    end
end

local function soundMode(self, inGearLocked)
    local d = self.def
    if (self.lastCut or 9) < 0.4 and self.pedalIn > 0.5 then return "limiter" end
    if not inGearLocked and self.pedalIn < 0.03 and math.abs(self.rpm - d.idle) < 120 then return "idle" end
    return "run"
end

-- 给声浪的油门（self.pedal）平滑地跟上目标（2026-12-01 App 负责人在电脑上复现换挡爆音：换挡时油门 1.0 → 0 一步切、0.25 秒后一步跳回，
-- 声音 60 ms 掉 18 dB 又 80 ms 冲回满幅，「断—嘭」）。换挡按真车减扭矩算（油门减一半，不是断油），下降 60 ms、回来 100 ms。
-- 断油（限速器）照样一步切：那是真的断油。
local function feedPedal(self, target, dt, hard)
    if hard then self.pedal = target return end
    local tau = target > self.pedal and 0.10 or 0.06
    self.pedal = self.pedal + (target - self.pedal) * math.min(1, dt / tau)
end

-- 互动：踏板 → 车
function V:stepSim(dt, pedal, brake)
    local c, d = self.car, self.def
    smoothPedal(self, pedal, dt)
    if self.shiftT > 0 then self.shiftT = self.shiftT - dt end

    -- 停着、踩着刹车：空挡（可以原地轰油门）；松开刹车踩油门：挂 1 挡起步
    if self.v < 0.3 and (brake > 0.05 or self.pedalIn < 0.02) then
        self.gear = 0
        self.v = 0
        self.pedal = self:freeRev(dt, self.pedalIn)
        self.mode = soundMode(self, false)
        liftCheck(self, dt)
        return
    end
    if self.gear == 0 then self:shift(self.v > 3 and self:pickGear(self.v) or 1); self.shiftT = 0 end

    self:autoShift(dt)
    local locked = true
    local T
    if self.shiftT > 0 then
        -- 换挡中：声音按减扭矩（油门减一半），车照样有七成的力往前推（自动挡换挡时扭矩不会完全断开，加速只是变小，不会变成减速）
        feedPedal(self, self.pedalIn * 0.5, dt)
        T = 0.7 * math.max(0, ES.torque(d, self.rpm, self.pedalIn))
        local target = self:engineRpmInGear(dt)
        self.rpm = self.rpm + (target - self.rpm) * math.min(1, dt / (c.shift * 0.4))
    else
        local target = self:engineRpmInGear(dt)
        local wr = self:wheelRpm(self.v, self.gear)
        locked = target <= wr + 30
        self.rpm = self.rpm + (target - self.rpm) * math.min(1, dt / 0.08)
        local p = self.pedalIn
        if self.rpm >= d.limiter then
            self.cutT = d.limiterCut or 0.15
            self.lastCut = 0
        end
        if (self.cutT or 0) > 0 then
            self.cutT = self.cutT - dt
            p = 0
        end
        self.lastCut = (self.lastCut or 9) + dt
        feedPedal(self, p, dt, (self.cutT or 0) > 0)
        T = ES.torque(d, self.rpm, p)
    end
    local F = T * c.gears[self.gear] * c.final * 0.9 / c.tireR
    F = math.min(F, (c.grip or 0.75) * c.mass * G)      -- 轮胎抓地力上限（再大就打滑）
    local Fb = brake * 1.0 * c.mass * G
    local a = (F - self:roadForce(self.v) - Fb) / (c.mass * 1.05)
    self.v = math.max(0, self.v + a * dt)
    if self.v < 0.3 and self.pedalIn < 0.02 then self.v = 0 end
    self.acc = a / G
    self.mode = soundMode(self, locked and self.gear > 0)
    liftCheck(self, dt)
end

-- 开车：车速 + 加速度 → 油门、挡位、转速
function V:stepDrive(dt, v, accG)
    local c, d = self.car, self.def
    self.v = v
    if self.shiftT > 0 then self.shiftT = self.shiftT - dt end

    -- 停着：1 秒没动 → 停车（静音或怠速，看设置）
    if v < 0.3 and math.abs(accG) < 0.03 then
        self.stopT = self.stopT + dt
    else
        self.stopT = 0
    end
    if self.stopT > 1.0 then
        self.gear = 0
        smoothPedal(self, 0, dt)
        self.pedal = self:freeRev(dt, 0)
        self.mode = self.stopMode == "idle" and "idle" or "off"
        return
    end
    if self.gear == 0 then self.gear = v > 3 and self:pickGear(v) or 1 end

    -- 需要的驱动力 = 质量 × 加速度 × 灵敏度 + 风阻滚阻 → 需要的发动机扭矩 → 反查扭矩表得到油门
    self:autoShift(dt)
    local rpm = self:engineRpmInGear(dt)
    -- 轻微减速（滑行、跟车微调，0.3 秒平均 > -0.08 g）：按巡航算油门，不掉到拖转那档
    local accRaw = accG
    self.aS = self.aS + (accG - self.aS) * math.min(1, dt / 0.3)
    if self.coastMode == "cruise" and accG < 0 and self.aS > -0.08 then accG = 0 end
    local Freq = c.mass * accG * G * self.sens + (v > 0.5 and self:roadForce(v) or 0)
    local Treq = Freq * c.tireR / (c.gears[self.gear] * c.final * 0.9)
    local p = 0
    if accG > -0.03 then
        for i = 0, 100 do
            p = i / 100
            if ES.torque(d, rpm, p) >= Treq then break end
        end
    end
    smoothPedal(self, p, dt)
    if self.shiftT > 0 then
        feedPedal(self, self.pedalIn * 0.5, dt)
        self.rpm = self.rpm + (rpm - self.rpm) * math.min(1, dt / (c.shift * 0.4))
    else
        feedPedal(self, self.pedalIn, dt)
        self.rpm = self.rpm + (rpm - self.rpm) * math.min(1, dt / 0.05)
    end
    liftCheck(self, dt)
    local braking = accRaw < -0.12
    if braking and self.brakeMode == "quiet" then
        self.mode = "off"
    else
        self.mode = soundMode(self, true)
    end
end

-- 给仪表：挡位文字
function V:gearText()
    return self.gear == 0 and "N" or tostring(self.gear)
end

return V
