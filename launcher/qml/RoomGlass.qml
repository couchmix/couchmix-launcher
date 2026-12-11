// Sample the pre-blurred scene so the software renderer only
// repaints the glass when the scene, panel geometry, or theme changes.
import QtQuick

Canvas {
    id: glass
    enum EdgeFade { NoFade, FadeTop, FadeBottom }
    property int edgeFade: RoomGlass.NoFade
    onEdgeFadeChanged: requestPaint()
    property bool activated: false
    onVisibleChanged: if (visible && !activated) activated = true
    Component.onCompleted: if (visible && !activated) activated = true
    readonly property url texture: activated ? root.glassTexture : ""
    property url loadedTexture
    readonly property color tint: Theme.ground
    readonly property bool light: Theme.light
    readonly property real u: root.u

    // One gutter around resting content. Focus animations can grow into it.
    readonly property real padding: 48 * u

    function updateTexture() {
        if (texture === loadedTexture)
            return
        if (loadedTexture.toString())
            unloadImage(loadedTexture)
        loadedTexture = texture
        if (texture.toString())
            loadImage(texture)
        requestPaint()
    }
    onTextureChanged: updateTexture()
    onImageLoaded: requestPaint()
    onTintChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    onXChanged: requestPaint()
    onYChanged: requestPaint()
    Connections {
        target: root
        function onWidthChanged() { glass.requestPaint() }
        function onHeightChanged() { glass.requestPaint() }
        function onRoomZoomChanged() { glass.requestPaint() }
    }

    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        if (width <= 0 || height <= 0)
            return
        const radius = edgeFade === RoomGlass.NoFade ? Math.min(26 * u, width / 2, height / 2) : 0
        ctx.save()
        ctx.beginPath()
        ctx.roundedRect(0, 0, width, height, radius, radius)
        ctx.clip()
        if (edgeFade !== RoomGlass.NoFade) {
            const top = edgeFade === RoomGlass.FadeTop
            const mask = ctx.createLinearGradient(0, top ? 0 : height, 0, top ? height : 0)
            mask.addColorStop(0, "black")
            mask.addColorStop(0.08, "black")
            mask.addColorStop(0.25, "rgba(0,0,0,0.85)")
            mask.addColorStop(0.75, "rgba(0,0,0,0.15)")
            mask.addColorStop(1, "transparent")
            ctx.fillStyle = mask
            ctx.fillRect(0, 0, width, height)
            ctx.globalCompositeOperation = "source-in"
        }
        ctx.fillStyle = glass.tint
        ctx.fillRect(0, 0, width, height)
        if (texture.toString() && isImageLoaded(texture)) {
            // Only the sampled artwork is soft. Clip once at the native
            // panel boundary so the cut edge has no blurred or refracted rim.
            const zoom = root.roomZoom
            const w = root.width * zoom, h = root.height * zoom
            const aspect = 16 / 9
            const imageWidth = Math.max(w, h * aspect)
            const imageHeight = imageWidth / aspect
            const origin = mapToItem(root, 0, 0)
            if (edgeFade !== RoomGlass.NoFade)
                ctx.globalCompositeOperation = "source-atop"
            ctx.globalAlpha = light ? 0.43 : 0.35
            ctx.drawImage(texture, root.width - w + (w - imageWidth) / 2 - origin.x,
                          root.height - h + (h - imageHeight) / 2 - origin.y, imageWidth, imageHeight)
        }
        ctx.restore()
    }
}
