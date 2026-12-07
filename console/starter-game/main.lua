-- Star Haul • 1–4 pilots. Move with a stick, D-pad or arrow keys.
local W, H = 960, 540
local g = love.graphics
local ink = {0.045, 0.055, 0.14}
local pilots = {{1, .46, .27}, {.25, .87, .99}, {.87, .52, .98}, {.53, .96, .48}}
local ships, stars, rocks, sky = {}, {}, {}, {}
local elapsed, winner, screen, font, big, small

local function ship(x, y, direction, color, scale)
    g.push()
    g.translate(x, y)
    g.rotate(direction)
    g.scale(scale)
    g.setColor(1, .75, .3)
    g.polygon("fill", -8, 4, -17 - 3 * math.sin(elapsed * 12), 0, -8, -4)
    g.setColor(color)
    g.polygon("fill", 16, 0, -11, -11, -7, 0, -11, 11)
    g.setColor(1, 1, .94)
    g.polygon("fill", 7, 0, -2, -3, -2, 3)
    g.pop()
end

local function crystal(x, y, size)
    g.setColor(1, .76, .25)
    g.polygon("fill", x, y-size, x+size, y, x, y+size, x-size, y)
    g.setColor(1, .98, .78)
    g.polygon("fill", x, y-size, x, y, x-size, y)
end

local function respawn(star)
    star.x, star.y = love.math.random(28,W-28), love.math.random(93,H-32)
end

local function join(pad)
    for _, p in ipairs(ships) do if p.pad == pad then return end end
    if #ships >= 4 then return end
    local i = #ships + 1
    ships[i] = {x=W*i/5, y=H*.65, pad=pad, score=0, shield=0, angle=-math.pi/2}
end

local function start(pad)
    ships, stars, rocks, winner = {}, {}, {}, nil
    screen = "race"
    join(pad)
    for i=1,5 do
        stars[i] = {}
        respawn(stars[i])
    end
    for i=1,8 do
        rocks[i] = {x=love.math.random(0,W), y=74+((i*59) % (H-100)), speed=40+i*13}
    end
end

function love.load()
    love.window.setTitle("Star Haul")
    love.window.setMode(W, H, {fullscreen=true, fullscreentype="desktop"})
    font, big, small = g.newFont(26), g.newFont(86), g.newFont(19)
    elapsed, screen = 0, "title"
    for i=1,140 do
        sky[i] = {love.math.random()*W, love.math.random()*H, love.math.random(1,3)}
    end
end

function love.keypressed(key)
    if key == "space" or key == "return" then
        if screen ~= "race" then start(nil) else join(nil) end
    end
end

function love.gamepadpressed(pad, button)
    if button == "a" or button == "start" then
        if screen ~= "race" then start(pad) else join(pad) end
    end
end

function love.joystickremoved(pad)
    for i,p in ipairs(ships) do
        if p.pad == pad then table.remove(ships,i); break end
    end
    if #ships == 0 then screen = "title" end
end

local function axes(p)
    if p.pad then
        local x,y = p.pad:getGamepadAxis("leftx"), p.pad:getGamepadAxis("lefty")
        if math.abs(x)<.18 then x=0 end
        if math.abs(y)<.18 then y=0 end
        if p.pad:isGamepadDown("dpleft") then x=-1 end
        if p.pad:isGamepadDown("dpright") then x=1 end
        if p.pad:isGamepadDown("dpup") then y=-1 end
        if p.pad:isGamepadDown("dpdown") then y=1 end
        return x,y
    end
    local held=love.keyboard.isDown
    return (held("right","d") and 1 or 0)-(held("left","a") and 1 or 0),
           (held("down","s") and 1 or 0)-(held("up","w") and 1 or 0)
end

function love.update(dt)
    dt = math.min(dt,.05)
    elapsed = elapsed + dt
    if screen ~= "race" then return end
    for _,r in ipairs(rocks) do r.x=(r.x+r.speed*dt+18)%(W+36)-18 end
    for i,p in ipairs(ships) do
        local dx,dy = axes(p)
        if dx~=0 or dy~=0 then
            local speed = 235/math.max(1,math.sqrt(dx*dx+dy*dy))
            p.angle = math.atan2(dy,dx)
            p.x = math.max(14,math.min(W-14,p.x+dx*speed*dt))
            p.y = math.max(78,math.min(H-15,p.y+dy*speed*dt))
        end
        p.shield = math.max(0,p.shield-dt)
        for _,s in ipairs(stars) do
            if (s.x-p.x)^2+(s.y-p.y)^2<22^2 then
                p.score=p.score+1
                respawn(s)
                if p.score==10 then winner=i; screen="win"; return end
            end
        end
        for _,r in ipairs(rocks) do
            if p.shield==0 and (r.x-p.x)^2+(r.y-p.y)^2<24^2 then
                p.score=math.max(0,p.score-1)
                p.shield=1.5
            end
        end
    end
end

function love.draw()
    local width,height = g.getDimensions()
    local scale = math.min(width/W,height/H)
    g.clear(ink)
    g.push()
    g.translate((width-W*scale)/2,(height-H*scale)/2)
    g.scale(scale)
    for _,s in ipairs(sky) do
        g.setColor(.38,.48,.7,s[3]/4)
        g.circle("fill",(s[1]-elapsed*s[3]*2)%W,s[2],s[3]*.7)
    end
    if screen == "race" then
        for _,r in ipairs(rocks) do
            g.setColor(.46,.34,.58)
            g.polygon("fill",r.x-16,r.y-5,r.x-5,r.y-14,r.x+10,r.y-11,r.x+15,r.y+4,r.x+2,r.y+12,r.x-11,r.y+9)
            g.setColor(.27,.21,.42); g.circle("fill",r.x-3,r.y-2,4)
        end
        for _,s in ipairs(stars) do crystal(s.x,s.y,9+math.sin(elapsed*5)*2) end
        for i,p in ipairs(ships) do
            if p.shield==0 or math.floor(p.shield*10)%2==0 then ship(p.x,p.y,p.angle,pilots[i],1) end
        end
        g.setColor(.09,.11,.23); g.rectangle("fill",0,0,W,58)
        g.setFont(font)
        for i,p in ipairs(ships) do
            g.setColor(pilots[i]); g.print("P"..i.."   "..p.score.."/10",18+(i-1)*175,10)
        end
        g.setColor(1,1,1); g.setFont(small); g.printf("A  •  JOIN",W-160,17,140,"right")
    else
        g.setColor(.17,.15,.35); g.circle("fill",797,146,97)
        g.setColor(.34,.27,.52); g.arc("line","open",797,146,115,-.5,2.65)
        for i=1,4 do ship(422+i*85,345-i*22,-.46,pilots[i],2.1) end
        for i=1,3 do crystal(802+i*28,214-i*17,13-i) end
        g.setFont(big); g.setColor(1,.94,.78)
        g.print(screen=="win" and ("P"..winner.." WINS!") or "STAR HAUL",52,78)
        g.setFont(font); g.setColor(.55,.84,.98)
        g.print("Race to ten crystals",57,193)
        g.setColor(.88,.89,.98); g.setFont(small)
        g.print("Fly with the stick or D-pad. Asteroids cost a crystal.",57,399)
        g.print("1–4 pilots     •     A or Enter to "..(screen=="win" and "race again" or "launch"),57,442)
    end
    g.pop()
end
