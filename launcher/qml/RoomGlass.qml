// Sample the pre-blurred scene so the software renderer only
// repaints the glass when the scene, panel geometry, or theme changes.
import QtQuick

Canvas {
    id: glass
    readonly property url texture: visible ? root.glassTexture : ""
    property url loadedTexture
    readonly property color tint: Theme.ground
    readonly property bool light: Theme.light
    readonly property real u: root.u

    // Shared outer inset in the launcher's 1080p design coordinates.
    readonly property real padding: 28 * u
    // Allow focused controls to grow into the gutter while retaining breathing room.
    readonly property real horizontalPadding: padding + 20 * u

    function updateTexture() {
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
        const radius = Math.min(26 * u, width / 2, height / 2)
        ctx.save()
        ctx.beginPath()
        ctx.roundedRect(0, 0, width, height, radius, radius)
        ctx.clip()
        ctx.fillStyle = glass.tint
        ctx.fillRect(0, 0, width, height)
        if (texture.toString() && isImageLoaded(texture)) {
            // Only the sampled artwork is soft. Clip once at the native
            // panel boundary so the cut edge has no blurred or refracted rim.
            const cover = root.gameArt !== ""
            const zoom = cover ? 1 : root.roomZoom
            const w = root.width * zoom, h = root.height * zoom
            const aspect = cover ? 1 : 16 / 9
            const imageWidth = Math.max(w, h * aspect)
            const imageHeight = imageWidth / aspect
            const origin = mapToItem(root, 0, 0)
            ctx.globalAlpha = light ? 0.43 : 0.35
            ctx.drawImage(texture, root.width - w + (w - imageWidth) / 2 - origin.x,
                          root.height - h + (h - imageHeight) / 2 - origin.y, imageWidth, imageHeight)
        }
        ctx.restore()
    }
}
