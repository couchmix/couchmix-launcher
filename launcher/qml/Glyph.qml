// A controller button's name in a badge: a circle for one letter (A, B),
// a rounded box for longer names (LB/RB, Start).
import QtQuick

Rectangle {
    property string label
    property color fill: root.cFg
    property color ink: root.cBg
    readonly property bool round: label.length === 1

    height: 40 * root.u
    width: round ? height : name.implicitWidth + 24 * root.u
    radius: height / 2
    color: fill

    Text {
        id: name
        anchors.centerIn: parent
        text: parent.label
        color: parent.ink
        font.family: root.sans
        font.pixelSize: (parent.round ? 26 : 22) * root.u
        font.bold: true
    }
}
