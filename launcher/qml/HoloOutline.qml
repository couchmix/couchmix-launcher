// A single polished foil edge. Allocate the surface only while focused.
import QtQuick

Loader {
    id: foil
    property real corner: 18 * root.u
    property real stroke: 5 * root.u
    property real overlap: 0  // tuck the inner edge over antialiased artwork
    property url silhouette
    readonly property real margin: stroke + 4 * root.u
    active: visible && width > 0 && height > 0
    x: -margin
    y: -margin
    width: parent.width + 2 * margin
    height: parent.height + 2 * margin

    sourceComponent: Canvas {
        id: surface
        objectName: foil.objectName
        readonly property url mask: foil.silhouette
        readonly property color glint: polish(root.foilPrimary, .93)
        readonly property var colors: [root.foilPrimary, root.foilSecondary, polish(root.foilSecondary, .56),
                                       glint, polish(root.foilPrimary, .50), root.foilPrimary,
                                       polish(root.foilSecondary, .22), root.foilPrimary]
        function polish(color, amount) {
            return Qt.tint(color, Qt.rgba(1, 1, 1, amount))
        }
        readonly property var stops: [0, .20, .34, .382, .42, .59, .79, 1]
        property real phase: 0
        property var glints: null
        property url loadedMask
        antialiasing: true

        function resetMask() {
            if (loadedMask.toString()) unloadImage(loadedMask)
            loadedMask = mask
            if (mask.toString()) loadImage(mask)
            glints = null
            requestPaint()
        }
        onMaskChanged: resetMask()
        Component.onCompleted: if (mask.toString() && !loadedMask.toString()) resetMask()
        onImageLoaded: { glints = null; requestPaint() }
        onWidthChanged: { glints = null; requestPaint() }
        onHeightChanged: { glints = null; requestPaint() }
        onColorsChanged: requestPaint()
        onPhaseChanged: requestPaint()
        Connections {
            target: foil
            function onCornerChanged() { surface.requestPaint() }
            function onStrokeChanged() { surface.glints = null; surface.requestPaint() }
        }
        Timer {
            running: surface.visible && root.live
            onRunningChanged: backend.anim("foil", running)
            Component.onDestruction: if (running) backend.anim("foil", false)
            repeat: true
            interval: 42
            onTriggered: surface.phase = (surface.phase + interval / 6200) % 1
        }

        function twinkle(ctx, x, y, pulse) {
            if (pulse <= 0) return
            const r = foil.stroke * 1.22 * pulse
            ctx.save()
            ctx.translate(x, y)
            ctx.scale(r, r)
            ctx.fillStyle = glint
            ctx.beginPath()
            ctx.moveTo(0, -1)
            ctx.quadraticCurveTo(0.09, -0.12, 0.82, 0)
            ctx.quadraticCurveTo(0.09, 0.12, 0, 1)
            ctx.quadraticCurveTo(-0.09, 0.12, -0.82, 0)
            ctx.quadraticCurveTo(-0.09, -0.12, 0, -1)
            ctx.fill()
            ctx.restore()
        }

        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            const w = width, h = height, s = foil.stroke
            const edge = foil.margin - s / 2 + foil.overlap
            const masked = mask.toString() !== ""
            const radius = Math.min(foil.corner + s / 2 - foil.overlap, w / 2 - edge, h / 2 - edge)
            if (masked) {
                if (!isImageLoaded(mask)) return
                const pad = foil.margin - s
                ctx.drawImage(mask, pad, pad, w - 2 * pad, h - 2 * pad)
                if (glints === null) {
                    // Attach a glint to the first painted pixel in each column.
                    const points = []
                    for (const fraction of [0.36, 0.70]) {
                        const x = Math.floor(w * fraction)
                        const column = ctx.getImageData(x, 0, 1, Math.floor(h)).data
                        for (let y = 0; y < Math.floor(h); ++y) {
                            if (column[y * 4 + 3] > 160) { points.push(Qt.point(x, y + s / 2)); break }
                        }
                    }
                    glints = points
                }
                ctx.globalCompositeOperation = "source-in"
            }

            // A repeating spectrum drifts diagonally through the foil. Close
            // stops form a narrow reflected highlight, flanked by cool ink.
            const grad = ctx.createLinearGradient(-w * phase, -h * phase,
                                                  w * (2 - phase), h * (2 - phase))
            // The gradient spans two item lengths and repeats once per length.
            for (let band = 0; band < 2; ++band) {
                for (let i = 0; i < stops.length; ++i) {
                    const t = (band + stops[i]) / 2
                    if (i || !band) grad.addColorStop(t, colors[i])
                }
            }
            if (masked) {
                ctx.fillStyle = grad
                ctx.fillRect(0, 0, w, h)
                ctx.globalCompositeOperation = "source-over"
            } else {
                ctx.strokeStyle = grad
                ctx.lineWidth = s
                ctx.beginPath()
                ctx.roundedRect(edge, edge, w - 2 * edge, h - 2 * edge, radius, radius)
                ctx.stroke()
            }
            const straight = Math.max(0, w - 2 * (edge + radius))
            const points = masked ? glints : [Qt.point(edge + radius + straight * .32, edge),
                                               Qt.point(edge + radius + straight * .73, h - edge)]
            for (let i = 0; i < points.length; ++i) {
                const beat = (phase + (i ? .57 : .08)) % 1
                const pulse = Math.max(0, 1 - Math.abs(beat - .22) / .105)
                twinkle(ctx, points[i].x, points[i].y, pulse * pulse * (3 - 2 * pulse))
            }
        }
    }
}
