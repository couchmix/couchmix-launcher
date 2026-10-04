// The buttons that do something here, as [button, what] pairs: A Select,
// B Back. The backend names them as on the pad in use: A is the button
// that confirms (the right one on a Nintendo pad), × on a PlayStation pad.
import QtQuick

Row {
    property var hints: []
    spacing: 36 * root.u

    Repeater {
        model: parent.hints
        delegate: Row {
            required property var modelData
            spacing: 12 * root.u
            Glyph {
                anchors.verticalCenter: parent.verticalCenter
                label: parent.modelData[0]
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: parent.modelData[1]
                color: root.cDim
                font.family: root.sans
                font.pixelSize: 28 * root.u
            }
        }
    }
}
