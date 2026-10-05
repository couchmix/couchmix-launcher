// A stroke icon, as the mockups draw theirs: a 24 by 24 SVG path, round
// caps and joins, scaled to the item. Painted once into an image (and
// again only when its path, colour or size changes), so drawing it costs
// nothing per frame.
import QtQuick

Canvas {
    id: icon
    property string path
    property color color: Theme.text
    property real stroke: 2  // in the path's 24ths

    antialiasing: true
    onPathChanged: requestPaint()
    onColorChanged: requestPaint()
    onStrokeChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()

    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        if (width <= 0 || height <= 0 || path === "")
            return
        ctx.scale(width / 24, height / 24)
        ctx.lineWidth = stroke
        ctx.lineCap = "round"
        ctx.lineJoin = "round"
        ctx.strokeStyle = color
        ctx.path = path
        ctx.stroke()
    }
}
