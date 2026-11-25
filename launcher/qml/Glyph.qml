// The hold prompt's button (PadTest): a 44 px disc with the B button's
// name, or a PlayStation pad's ○, which is drawn, not typed: Figtree has no
// glyph for it.
import QtQuick

Rectangle {
    id: glyph
    property string label
    readonly property var drawn: ({"○": "circle"})
    readonly property real u: root.u

    height: 44 * u
    width: height
    radius: height / 2
    color: Theme.text

    Text {
        id: name
        anchors.centerIn: parent
        visible: glyph.drawn[glyph.label] === undefined
        textFormat: Text.PlainText
        text: glyph.label
        color: Theme.ground
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 24 * glyph.u
    }

    Icon {
        anchors.centerIn: parent
        visible: glyph.drawn[glyph.label] !== undefined
        width: 26 * glyph.u
        height: width
        path: visible ? Theme.icons[glyph.drawn[glyph.label]] : ""
        color: Theme.ground
        stroke: 2.6
    }
}
