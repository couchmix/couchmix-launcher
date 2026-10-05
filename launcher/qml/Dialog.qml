// A yes/no question over everything: "Uninstall X?" before a page command
// that loses something, or a controller asking BlueZ to connect. A says
// yes, B says no, and the buttons say so, named as on the pad in use.
// Restart and Shut down's confirm is the exception: it has a focus, on
// Cancel when it opens (info.focus "no"), A presses the focused button and
// the hints say so (milestone 012).
import QtQuick

Item {
    id: dlg
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.dialog
    readonly property bool warn: info.kind === "confirm"
    readonly property string focusOn: info.focus || ""  // "yes", "no", or "" (A yes, B no)
    readonly property bool focusing: focusOn !== ""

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
                    objectName: "dialogYes"
                    readonly property bool lit: !dlg.focusing || dlg.focusOn === "yes"
                    width: yes.implicitWidth + 70 * dlg.u
                    height: 84 * dlg.u
                    radius: 16 * dlg.u
                    color: !lit ? root.cPanelHi : dlg.warn ? root.cBad : root.cAccent
                    Row {
                        id: yes
                        anchors.centerIn: parent
                        spacing: 14 * dlg.u
                        Glyph {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: !dlg.focusing
                            label: backend.buttons.A || "A"
                            fill: root.cBg
                            ink: dlg.warn ? root.cBad : root.cAccent
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.info.yes || "Yes"
                            color: parent.parent.lit ? root.cBg : root.cFg
                            font.family: root.sans
                            font.pixelSize: 34 * dlg.u
                            font.bold: true
                        }
                    }
                }
                Rectangle {
                    objectName: "dialogNo"
                    readonly property bool lit: dlg.focusOn === "no"
                    width: no.implicitWidth + 70 * dlg.u
                    height: 84 * dlg.u
                    radius: 16 * dlg.u
                    color: lit ? root.cAccent : root.cPanelHi
                    Row {
                        id: no
                        anchors.centerIn: parent
                        spacing: 14 * dlg.u
                        Glyph {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: !dlg.focusing
                            label: backend.buttons.B || "B"
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: dlg.info.no || "No"
                            color: parent.parent.lit ? root.cBg : root.cFg
                            font.family: root.sans
                            font.pixelSize: 34 * dlg.u
                            font.bold: true
                        }
                    }
                }
            }
            // With a focus, A presses the focused button: say so.
            Hints {
                objectName: "dialogHints"
                anchors.horizontalCenter: parent.horizontalCenter
                visible: dlg.focusing
                hints: dlg.focusing ? backend.hints : []
            }
        }
    }
}
