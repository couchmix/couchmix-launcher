// A game's placeholder cover, since no manifest has one yet: its colour,
// diagonal stripes and its initials, the same every time for the same game
// (library_ui.cover). Drawn once into a texture (layer), so focus moves
// scale one image rather than dozens of stripes.
import QtQuick

Rectangle {
    id: c
    property var spec: ({})
    readonly property real side: width
    readonly property real step: Math.max(4, ((spec.stripeW || 0.1) + (spec.gap || 0.1)) * side)

    color: spec.bg || root.cPanel
    clip: true
    layer.enabled: true
    layer.smooth: true

    Repeater {
        model: Math.ceil(2 * c.side / c.step) + 1
        delegate: Rectangle {
            required property int index
            // stripeW and gap are measured across the tile, as the stand-in
            // drew them; at 45 degrees a stripe that wide is narrower by
            // sqrt(2). Unscaled, the widest stripes with the smallest gaps
            // closed up into a plain tile.
            width: (c.spec.stripeW || 0.1) * c.side * Math.SQRT1_2
            height: c.side * 1.5
            x: -c.side / 2 + index * c.step - width / 2
            y: (c.side - height) / 2
            rotation: 45 * (c.spec.slant || 1)
            antialiasing: true
            color: c.spec.stripe || root.cPanelHi
        }
    }

    Text {
        anchors.centerIn: parent
        text: c.spec.initials || ""
        color: root.cFg
        style: Text.Raised
        styleColor: "#40000000"
        font.family: root.sans
        font.pixelSize: c.side * 0.34
        font.bold: true
    }

    Rectangle {
        anchors.fill: parent
        color: "transparent"
        border.color: "#30ffffff"
        border.width: Math.max(1, 2 * root.u)
    }
}
