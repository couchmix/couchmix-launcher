// A controller button's name in a badge (used by PadTest's hold prompt): a 44 px
// disc for one letter or symbol (A, B, +), a pill for longer names (LB/RB,
// Start). The Menu/Options button's lines (≡) and a PlayStation pad's
// symbols are drawn, not typed: Figtree has no glyphs for them.
import QtQuick

Rectangle {
    id: glyph
    property string label
    property color fill: Theme.text
    property color ink: Theme.ground
    readonly property var drawn: ({"≡": "menu", "×": "cross", "○": "circle", "□": "square", "△": "triangle"})
    readonly property bool round: label.length === 1
    readonly property real u: root.u

    height: 44 * u
    width: round ? height : name.implicitWidth + 28 * u
    radius: height / 2
    color: fill

    Text {
        id: name
        anchors.centerIn: parent
        visible: glyph.drawn[glyph.label] === undefined
        textFormat: Text.PlainText
        text: glyph.label
        color: glyph.ink
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: (glyph.label === "+" ? 30 : glyph.round ? 24 : 20) * glyph.u
    }

    Icon {
        anchors.centerIn: parent
        visible: glyph.drawn[glyph.label] !== undefined
        width: 26 * glyph.u
        height: width
        path: visible ? Theme.icons[glyph.drawn[glyph.label]] : ""
        color: glyph.ink
        stroke: 2.6
    }
}
