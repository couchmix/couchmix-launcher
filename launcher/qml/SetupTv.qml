// The first-time setup's last step (milestone 018), the TV check, laid
// out as the pairing screen: centred, the title "Does this look right?",
// a line saying the mode the TV is in (the automatic one, as picked), and
// two buttons as a dialog has them, side by side: Keep, focused, and
// Choose another, which opens the TV mode picker over it. Keep ends the
// setup on home. The top bar says the step. Under the buttons, muted, the
// time zone (decided 2026-10-08): the one looked up, or what it is until
// then, and that Settings changes it.
import QtQuick

Fader {
    id: tv

    readonly property real u: root.u
    readonly property var info: backend.setuptv
    readonly property var buttons: info.buttons || []

    RoomGlass {
        anchors.fill: page
        anchors.margins: -padding
    }

    Column {
        id: page
        objectName: "setupTvPage"
        x: (tv.width - width) / 2
        y: 300 * tv.u
        width: 960 * tv.u

        Item {
            width: parent.width
            height: 70.4 * tv.u
            Text {
                objectName: "setupTvTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: tv.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * tv.u
                font.letterSpacing: -0.64 * tv.u
            }
        }

        Item { width: 1; height: 24 * tv.u }

        Item {
            width: parent.width
            height: line.lineCount * 44.8 * tv.u
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                objectName: "setupTvLine"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (44.8 * tv.u - fm.height) / 2
                width: Theme.balanced(text, 820 * tv.u, fm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * tv.u
                textFormat: Text.PlainText
                text: tv.info.line || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * tv.u
            }
        }

        Item { width: 1; height: 72 * tv.u }

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24 * tv.u
            Repeater {
                model: tv.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: "setupTvButton"
                    width: 380 * tv.u
                    height: 84 * tv.u
                    focused: !root.modalOpen && index === (tv.info.focus || 0)
                    fill: focused ? Theme.focusTint : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * tv.u
                    }
                }
            }
        }

        Item { width: 1; height: 64 * tv.u }

        Item {
            visible: zone.text !== ""
            width: parent.width
            height: zone.lineCount * 39.2 * tv.u
            FontMetrics {
                id: zfm
                font: zone.font
            }
            Text {
                id: zone
                objectName: "setupTvZone"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (39.2 * tv.u - zfm.height) / 2
                width: Theme.balanced(text, 1200 * tv.u, zfm)  // one line, unless it's long
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 39.2 * tv.u
                textFormat: Text.PlainText
                text: tv.info.zone || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * tv.u
            }
        }
    }
}
