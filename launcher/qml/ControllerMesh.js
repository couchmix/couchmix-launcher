// Orthographic controller model, in faceplate pixels. X points right, Y down,
// and positive Z faces the player. Each ring is a cross-section of a solid.
.pragma library

// Left half of the photographed faceplate at Z=0: X, top edge, bottom edge.
const profile = [
    [22,360,401], [24,340,418], [27,321,433], [32,295,451], [42,254,472],
    [56,206,493], [74,154,509], [98,101,518], [122,65,518], [148,42,509],
    [174,28,490], [200,21,463], [224,19,438], [248,21,416], [272,28,400],
    [292,39,393], [312,54,390], [331,62,389], [350,64,389], [380,65,389],
    [412,65,389], [440,65,389], [460,65,388]
]

function housing() {
    const columns = profile.concat(profile.slice(0, -1).reverse().map(p => [920-p[0], p[1], p[2]]))
    const outline = columns.map(p => [p[0], p[1]])
                          .concat(columns.reverse().map(p => [p[0], p[2]]))
    return [[0.89,-110], [0.95,-101], [0.982,-85], [0.994,-58], [1,-34], [1,0]].map(section =>
        outline.map(p => [460 + section[0]*(p[0]-460), 270 + section[0]*(p[1]-270), section[1]]))
}

// The bumper follows the crown of the faceplate. The trigger sits farther
// inboard on the back wall, below the front silhouette at zero pitch.
const triggerX = 248, triggerY = 55
const bumperX = 212, bumperY = 29
function shoulder(rear, right) {
    const sections = rear ? [[0.76,-111], [0.94,-107], [1,-98], [1,-66], [0.96,-59], [0.82,-55]]
                          : [[0.84,-53], [0.98,-49], [1,-40], [1,-8], [0.98,3], [0.92,7]]
    const rings = []
    for (const [scale, z] of sections) {
        const ring = []
        for (let i=0; i<48; ++i) {
            const t = (right ? -1 : 1)*i*Math.PI/24
            const ct = Math.cos(t), st = Math.sin(t)
            const along = Math.sign(ct)*Math.pow(Math.abs(ct), 0.72)*scale
            const x = (rear ? triggerX : bumperX) + (rear ? 58 : 101)*along
            const crown = rear ? triggerY + 5*along*along
                               : bumperY + 42*Math.pow((x-228)/101, 2)
            const y = crown + (rear ? 10 : 10.5)*Math.sign(st)*Math.pow(Math.abs(st), 0.7)*scale
            ring.push([right ? 920-x : x, y, z])
        }
        rings.push(ring)
    }
    return rings
}

const body = housing()
const bumpers = [shoulder(false, false), shoulder(false, true)]
const triggers = [shoulder(true, false), shoulder(true, true)]

// Pivot the rear paddle into the case by up to 18 degrees on a full pull.
function hinge(y, z, c, s) {
    const pivotY = triggerY + 19
    return [pivotY + (y-pivotY)*c - (z+54)*s, -54 + (y-pivotY)*s + (z+54)*c]
}

function screenY(y, z, c, s) { return 278 + (y-268)*c + (z+48)*s }

function fill(ctx, points, style, seal) {
    ctx.beginPath()
    ctx.moveTo(points[0][0], points[0][1])
    for (let i=1; i<points.length; ++i)
        ctx.lineTo(points[i][0], points[i][1])
    ctx.closePath()
    ctx.fillStyle = style
    ctx.fill()
    if (seal) {
        // Join adjacent facets at subpixel boundaries with the same material.
        ctx.strokeStyle = style
        ctx.lineWidth = 0.85
        ctx.stroke()
    }
}

function material(light, active) {
    const neutral = [52, 46, 42], amber = [229, 109, 47]
    const rgb = neutral.map((v,i) => Math.min(255, Math.round((v+(amber[i]-v)*active)*light)))
    return "rgb("+rgb.join(",")+")"
}

function draw(ctx, rings, c, s, active, pull, shell) {
    const angle = pull*Math.PI/10, hc = Math.cos(angle), hs = Math.sin(angle)
    const points = rings.map(ring => ring.map(p => {
        const yz = pull ? hinge(p[1],p[2],hc,hs) : [p[1],p[2]]
        return [p[0], screenY(yz[0],yz[1],c,s)]
    }))
    // Rings run from the underside to the front. Only projected facets
    // winding toward the camera are visible, including on the sculpted grips.
    for (let k=1; k<rings.length; ++k) {
        const a = points[k-1], b = points[k]
        for (let i=0; i<b.length; ++i) {
            const j = (i+1)%b.length
            const dx = a[j][0]-a[i][0], dy = a[j][1]-a[i][1]
            if (dx*(b[i][1]-a[i][1]) - dy*(b[i][0]-a[i][0]) <= 0)
                continue
            const v = rings[k-1][i], w = rings[k-1][j], u = rings[k][i]
            const tx = w[0]-v[0], ty = w[1]-v[1], dz = u[2]-v[2]
            const nx = ty*dz, ny = -tx*dz, nz = tx*(u[1]-v[1])-ty*(u[0]-v[0])
            const norm = Math.sqrt(nx*nx+ny*ny+nz*nz)
            const diffuse = (-0.3*nx - 0.78*ny + 0.52*nz)/(norm || 1)
            const specular = Math.max(0,(-0.22*nx - 0.87*ny + 0.44*nz)/(norm || 1))
            let light = 0.58 + 0.63*Math.max(0,diffuse) + 0.41*Math.pow(specular,10)
            if (shell) light *= [0, 0.65, 0.76, 0.84, 0.97, 1][k]
            fill(ctx,[a[i],a[j],b[j],b[i]],material(light,active),true)
        }
    }
    if (!shell) {
        const cap = points[points.length-1]
        const ys = cap.map(p => p[1])
        const g = ctx.createLinearGradient(0,Math.min.apply(null,ys),0,Math.max.apply(null,ys))
        g.addColorStop(0,material(1.48,active))
        g.addColorStop(0.43,material(1.08,active))
        g.addColorStop(1,material(0.72,active))
        fill(ctx,cap,g,false)
    }
}


// The USB-C recess is set into the top wall. Its opening faces the same
// direction as the triggers; the faceplate hides it in the resting pose.
function port(ctx, c, s) {
    function slot(width, depth, z, color) {
        const points = []
        for (let i=0; i<32; ++i) {
            const t = i*Math.PI/16, tx = Math.cos(t), tz = Math.sin(t)
            const pz = z + depth*Math.sign(tz)*Math.pow(Math.abs(tz),0.75)
            const y = 65 - (pz+34)*0.12
            points.push([460+width*Math.sign(tx)*Math.pow(Math.abs(tx),0.53), screenY(y,pz,c,s)])
        }
        fill(ctx,points,color,false)
    }
    slot(30,8,-59,"#70675d")
    slot(27,6.5,-59,"#191715")
    slot(18,1.7,-58.5,"#746d61")
}
