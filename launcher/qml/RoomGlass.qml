// Sample a small pre-blurred room texture so the software renderer only
// repaints the glass when the scene, panel geometry, or theme changes.
import QtQuick

Canvas {
    id: glass
    readonly property url texture: visible ? root.roomGlassTexture : ""
    property url loadedTexture
    readonly property color tint: Theme.ground
    readonly property bool light: Theme.light
    readonly property real u: root.u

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
        const roomWidth = root.width * root.roomZoom
        const roomHeight = root.height * root.roomZoom
        const scale = Math.max(roomWidth / 320, roomHeight / 180)
        const left = root.width - roomWidth + (roomWidth - 320 * scale) / 2 - x
        const top = root.height - roomHeight + (roomHeight - 180 * scale) / 2 - y
        const radius = Math.min(32 * u, height / 2)
        const ready = texture.toString() && isImageLoaded(texture)
        // The lip bends the view slightly more than the flat face.
        function surface(inset, zoom) {
            ctx.save()
            ctx.beginPath()
            ctx.roundedRect(inset, inset, width - 2 * inset, height - 2 * inset,
                            radius - inset, radius - inset)
            ctx.clip()
            ctx.fillStyle = glass.tint
            ctx.fillRect(0, 0, width, height)
            if (ready) {
                ctx.globalAlpha = light ? 0.43 : 0.35
                ctx.drawImage(texture, width / 2 + (left - width / 2) * zoom,
                              height / 2 + (top - height / 2) * zoom,
                              320 * scale * zoom, 180 * scale * zoom)
            }
            ctx.restore()
        }
        surface(0, 1.09)
        if (radius > 4 * u)
            surface(4 * u, 1.025)
    }
}
