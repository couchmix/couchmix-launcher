// A question over everything, in the milestone 014 design: the screen
// under the ground's scrim, as behind the Options menu, and a raised panel
// in the middle with the question, a muted line on what it means, and its
// two buttons, the answer that goes ahead at the right. "Uninstall X?",
// "Close X and start Y?", whether a game may use the network, a
// controller asking BlueZ to connect, keeping a display mode.
//
// Most are A for yes and B for no, and each button carries its button's
// name, as on the pad in use. Restart and Shut down's confirm is the
// exception (milestone 012): it has a focus, on Cancel when it opens
// (info.focus "no"), the focused button has the ring, A presses it, and
// the hints say so where they always are.
import QtQuick

Item {
    id: dlg
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.dialog
    readonly property string focusOn: info.focus || ""  // "yes", "no", or "" (A yes, B no)
    readonly property bool focusing: focusOn !== ""

    visible: shown

    Rectangle {
        anchors.fill: parent
        color: Theme.scrim
    }

    Rectangle {
        id: box
        objectName: "dialogBox"
        anchors.centerIn: parent
        width: 1040 * dlg.u
        height: col.height + 112 * dlg.u
        radius: 30 * dlg.u
        color: Theme.raised

        Column {
            id: col
            x: 56 * dlg.u
            y: 56 * dlg.u
            width: parent.width - 112 * dlg.u

            Text {
                objectName: "dialogTitle"
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: dlg.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 48 * dlg.u
                font.letterSpacing: -0.48 * dlg.u
                lineHeightMode: Text.FixedHeight
                lineHeight: 52.8 * dlg.u
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
            Item { width: 1; height: 20 * dlg.u; visible: bodyBox.visible }
            // Its lines balanced, as the pairing screen's subtitle: no
            // word left alone on the last one.
            Item {
                id: bodyBox
                width: parent.width
                height: body.height
                visible: body.text !== ""
                FontMetrics {
                    id: bodyFm
                    font: body.font
                }
                Text {
                    id: body
                    objectName: "dialogBody"
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: Theme.balanced(text, parent.width, bodyFm)
                    horizontalAlignment: Text.AlignHCenter
                    text: dlg.info.body || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 30 * dlg.u
                    lineHeightMode: Text.FixedHeight
                    lineHeight: 42 * dlg.u
                    wrapMode: Text.Wrap
                    maximumLineCount: 6
                    elide: Text.ElideRight
                }
            }
            Item { width: 1; height: 48 * dlg.u }
            Row {
                spacing: 24 * dlg.u
                Answer {
                    objectName: "dialogNo"
                    which: "no"
                    button: backend.buttons.B || "B"
                    text: dlg.info.no || "No"
                }
                Answer {
                    objectName: "dialogYes"
                    which: "yes"
                    button: backend.buttons.A || "A"
                    text: dlg.info.yes || "Yes"
                }
            }
        }
    }

    // With a focus, A presses the focused button: the hints say so, where
    // every screen has them (Main.qml's are hidden under a dialog).
    Hints {
        objectName: "dialogHints"
        visible: dlg.focusing
        anchors.right: parent.right
        anchors.rightMargin: 120 * dlg.u
        y: parent.height - (48 + 56) * dlg.u
        hints: dlg.focusing ? backend.hints : []
    }

    component Answer: Ringed {
        id: a
        property string which
        property string button
        property string text
        width: (col.width - 24 * dlg.u) / 2
        height: 84 * dlg.u
        focused: dlg.focusOn === which
        fill: Theme.raised2

        Row {
            anchors.centerIn: parent
            spacing: 14 * dlg.u
            Glyph {
                anchors.verticalCenter: parent.verticalCenter
                visible: !dlg.focusing
                label: a.button
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, a.width - 120 * dlg.u)
                elide: Text.ElideRight
                text: a.text
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 30 * dlg.u
            }
        }
    }
}
