// A yes/no question over everything: "Uninstall X?" before a page command
// that loses something, or a controller asking BlueZ to connect. A says
// yes, B says no, and the buttons say so, named as on the pad in use.
import QtQuick

Item {
    id: dlg
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.dialog
    readonly property bool warn: info.kind === "confirm"

    visible: shown

    Rectangle {
        anchors.fill: parent
        color: "#a0000000"
    }

    Rectangle {
        id: box
        anchors.centerIn: parent
        width: 1180 * dlg.u
        height: col.height + 100 * dlg.u
        radius: 24 * dlg.u
        color: root.cPanel
        border.color: dlg.warn ? root.cBad : root.cAccent
        border.width: 4 * dlg.u

        Column {
            id: col
            anchors.horizontalCenter: parent.horizontalCenter
            y: 50 * dlg.u
            width: parent.width - 120 * dlg.u
            spacing: 22 * dlg.u

            Text {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: dlg.info.title || ""
                color: root.cFg
                font.family: root.sans
                font.pixelSize: 48 * dlg.u
                font.bold: true
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
            Text {
                width: parent.width
                visible: text !== ""
                horizontalAlignment: Text.AlignHCenter
                text: dlg.info.body || ""
                color: root.cDim
                font.family: root.sans
                font.pixelSize: 32 * dlg.u
                wrapMode: Text.Wrap
            }
            Item { width: 1; height: 10 * dlg.u }
            Row {
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: 40 * dlg.u
                Rectangle {
                    width: yes.implicitWidth + 70 * dlg.u
                    height: 84 * dlg.u
                    radius: 16 * dlg.u
                    color: dlg.warn ? root.cBad : root.cAccent
                    Row {
                        id: yes
                        anchors.centerIn: parent
                        spacing: 14 * dlg.u
                        Glyph {
                            anchors.verticalCenter: parent.verticalCenter
                            label: backend.buttons.A || "A"
                            fill: root.cBg
                            ink: dlg.warn ? root.cBad : root.cAccent
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.info.yes || "Yes"
                            color: root.cBg
                            font.family: root.sans
                            font.pixelSize: 34 * dlg.u
                            font.bold: true
                        }
                    }
                }
                Rectangle {
                    width: no.implicitWidth + 70 * dlg.u
                    height: 84 * dlg.u
                    radius: 16 * dlg.u
                    color: root.cPanelHi
                    Row {
                        id: no
                        anchors.centerIn: parent
                        spacing: 14 * dlg.u
                        Glyph { anchors.verticalCenter: parent.verticalCenter; label: backend.buttons.B || "B" }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.info.no || "No"
                            color: root.cFg
                            font.family: root.sans
                            font.pixelSize: 34 * dlg.u
                            font.bold: true
                        }
                    }
                }
            }
        }
    }
}
