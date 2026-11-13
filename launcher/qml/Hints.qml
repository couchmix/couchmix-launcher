// The buttons that do something here, as [button, what] pairs, A
// rightmost as on the pad: + Options, B Back, A Start. The backend names
// them as on the pad in use (console.py's hints). Placed by its parent,
// right-aligned, 56 px tall.
import QtQuick

Row {
    id: hints
    property var hints: []
    readonly property real u: root.u
    spacing: 44 * u
    height: 56 * u

    Repeater {
        model: hints.hints
        delegate: Row {
            required property var modelData
            anchors.verticalCenter: parent.verticalCenter
            spacing: 14 * hints.u
            Glyph {
                anchors.verticalCenter: parent.verticalCenter
                label: parent.modelData[0]
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: parent.modelData[1]
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * hints.u
            }
        }
    }
}
