// A question over everything, in the milestone 014 design: the screen
// under the ground's scrim, as behind the Options menu, and a raised panel
// in the middle with the question, a muted line on what it means, and its
// two buttons. "Delete X?", "Close X and start Y?", whether a game may use
// the network, a controller asking BlueZ to connect, keeping a display
// mode, Forget, Restart and Shut down.
//
// Every one has buttons you select (milestone 015): the action at the
// left, Cancel (or what stands for it) at the right; the focused one has
// the ring (info.focus "yes" or "no"), left and right move it, A presses
// it and B cancels, as the hints say where they always are. The focus
// starts on the action, or on Cancel where the action can't be taken back.
import QtQuick

Item {
    id: dlg
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.dialog
    readonly property string focusOn: info.focus || "yes"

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
                textFormat: Text.PlainText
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
                    width: dlg.info.kind === "network" ? parent.width : Theme.balanced(text, parent.width, bodyFm)
                    horizontalAlignment: Text.AlignHCenter
                    textFormat: Text.PlainText
                    text: dlg.info.body || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: (dlg.info.kind === "network" ? 26 : 30) * dlg.u
                    lineHeightMode: Text.FixedHeight
                    lineHeight: (dlg.info.kind === "network" ? 34 : 42) * dlg.u
                    wrapMode: Text.Wrap
                    maximumLineCount: dlg.info.kind === "network" ? 12 : 6
                    elide: Text.ElideRight
                }
            }
            Item { width: 1; height: 48 * dlg.u; visible: !dlg.info.waiting }
            Row {
                visible: !dlg.info.waiting
                spacing: 24 * dlg.u
                Answer {
                    objectName: "dialogYes"
                    which: "yes"
                    text: dlg.info.yes || "Yes"
                }
                Answer {
                    objectName: "dialogNo"
                    which: "no"
                    text: dlg.info.no || "Cancel"
                }
            }
        }
    }

    // A presses the focused button: the hints say so, where every screen
    // has them (Main.qml's are hidden under a dialog).
    Hints {
        objectName: "dialogHints"
        anchors.right: parent.right
        anchors.rightMargin: 120 * dlg.u
        y: parent.height - (48 + 56) * dlg.u
        hints: backend.hints
    }

    // A button: the raised step's fill, and the focus ring when it has
    // the focus, as every focused row has (Ringed.qml).
    component Answer: Ringed {
        id: a
        property string which
        property string text
        width: (col.width - 24 * dlg.u) / 2
        height: 84 * dlg.u
        focused: dlg.focusOn === which
        fill: Theme.raised2

        Text {
            anchors.centerIn: parent
            width: Math.min(implicitWidth, a.width - 60 * dlg.u)
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: a.text
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 30 * dlg.u
        }
    }
}
