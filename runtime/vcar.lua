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
    self.car = def.car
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
    self.stopMode = "mute"   -- 停车：mute 静音 / idle 怠速
    self.brakeMode = "lift"  -- 刹车、动能回收：lift 松油门的声音 / quiet 渐渐安静
    self.shiftMode = "sport" -- 开车时轻油门的换挡：sport 转速高一点（巡航约在 怠速 + 25%–45% 转速范围）/ eco 早升挡（原来的）
    self.coastMode = "cruise"-- 轻微减速（> -0.08 g）：cruise 按巡航的油门 / overrun 拖转（原来的，发动机没在烧，声音像「嚓嚓」的摩擦）
    self.aS = 0
    return self
end

function V:wheelRpm(v, g)
    local c = self.car
    return v / c.tireR * 60 / (2 * math.pi) * c.gears[g] * c.final
end

function V:roadForce(v)
    local c = self.car
    return c.roll + 0.5 * 1.2 * c.cd * c.area * v * v
end

-- 自动换挡：油门越大，升挡越晚（全油门顶到限速器前一点）；转速太低降挡；深踩时能降就降（kickdown）
function V:autoShift(dt, driving)
    local c, d = self.car, self.def
    self.hold = self.hold - dt
    if self.gear < 1 or self.shiftT > 0 or self.hold > 0 then return end
    local p = self.pedalIn
    local span = d.limiter - d.idle
    local sport = driving and self.shiftMode == "sport"
    local low = d.idle + (sport and 0.45 or 0.3) * span  -- 轻油门升挡转速（Emira：运动 约 3500，经济 约 2600）
    local floor = sport and d.idle + 0.25 * span or d.idle * 1.6   -- 低于这个转速降挡（运动：巡航不掉到低转的闷、抖区）
    local upAt = low + (d.limiter * 0.96 - low) * clamp((p - 0.1) / 0.5, 0, 1) ^ 1.2
    local r = self:wheelRpm(self.v, self.gear)
    -- 深踩超过 0.3 秒才算 kickdown（避免刚升挡、油门估算一跳就又降回去）
    if p > 0.9 then self.deepT = (self.deepT or 0) + dt else self.deepT = 0 end
    if self.gear < #c.gears and r > upAt then
        self:shift(self.gear + 1)
    elseif self.gear > 1 then
        local lower = self:wheelRpm(self.v, self.gear - 1)
        local want = p > 0.35 and r < d.idle + 0.17 * span + 0.42 * span * (p - 0.35) and lower < upAt * 0.85
        if (r < floor and lower < upAt * 0.95) or r < d.idle * 1.6 or want or (self.deepT > 0.3 and r < d.limiter * 0.6 and lower < d.limiter * 0.8) then
            self:shift(self.gear - 1)
            self.deepT = 0
        end
    end
end

function V:shift(g)
    self.gearFrom = self.gear
    self.gear = g
    self.shiftT = self.car.shift
    self.hold = g > (self.gearFrom or 0) and 1.0 or 0.6
end

-- 起步：1 挡车轮转速低于「起步转速」时离合器半联动，发动机转速不跟车轮
function V:engineRpmInGear(dt)
    local d = self.def
    local wr = self:wheelRpm(self.v, self.gear)
    if self.gear == 1 then
        local launch = d.idle + 0.33 * (d.limiter - d.idle) * clamp(self.pedalIn * 2.5, 0, 1)   -- 起步转速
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
    if self.gear == 0 then self:shift(1); self.shiftT = 0 end

    self:autoShift(dt)
    local locked = true
    local T
    if self.shiftT > 0 then
        -- 换挡中：断油，转速滑到新挡
        self.pedal = 0
        T = 0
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
        self.pedal = p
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
    if self.gear == 0 then self.gear = 1 end

    -- 需要的驱动力 = 质量 × 加速度 × 灵敏度 + 风阻滚阻 → 需要的发动机扭矩 → 反查扭矩表得到油门
    self:autoShift(dt, true)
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
        self.pedal = 0
        self.rpm = self.rpm + (rpm - self.rpm) * math.min(1, dt / (c.shift * 0.4))
    else
        self.pedal = self.pedalIn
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
