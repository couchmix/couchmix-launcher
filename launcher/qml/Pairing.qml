// The pairing screen, like the Switch's: while it's up couchmix-bt pairs
// every pad put in pairing mode, and each shows here with its player
// number, along with the pads already connected. A line at the top says
// what to do. It stays until B, or Done (its one button); the pad icon
// pulses while couchmix-bt is looking.
import QtQuick

Fader {
    id: pair

    readonly property real u: root.u
    readonly property real margin: 120 * u
    readonly property var info: backend.pairing
    readonly property var pads: info.pads || []

    Text {
        x: pair.margin
        y: 48 * pair.u
        text: pair.info.title || ""
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 56 * pair.u
        font.bold: true
    }

    Text {
        objectName: "pairLine"
        x: pair.margin
        y: 140 * pair.u
        width: parent.width - 2 * pair.margin
        text: pair.info.line || ""
        color: pair.info.tone === "bad" ? root.cBad : root.cFg
        font.family: root.sans
        font.pixelSize: 36 * pair.u
        wrapMode: Text.Wrap
        maximumLineCount: 2
        elide: Text.ElideRight
    }

    PadIcon {
        id: icon
        x: pair.margin
        y: 270 * pair.u
        width: 240 * pair.u
        color: pair.info.active ? root.cBusy : root.cDim
        SequentialAnimation on opacity {
            running: pair.info.active === true && pair.active && root.live
            loops: Animation.Infinite
            onRunningChanged: {
                backend.anim("pairing", running)
                if (!running)
                    icon.opacity = 1  // not left half faded when pairing ends
            }
            NumberAnimation { from: 1; to: 0.35; duration: 900; easing.type: Easing.InOutSine }
            NumberAnimation { from: 0.35; to: 1; duration: 900; easing.type: Easing.InOutSine }
        }
    }

    // Done: the screen's one button, so it always has the focus.
    Rectangle {
        objectName: "pairDone"
        x: pair.margin
        y: icon.y + icon.height + 80 * pair.u
        width: done.implicitWidth + 70 * pair.u
        height: 84 * pair.u
        radius: 16 * pair.u
        color: root.cAccent
        Row {
            id: done
            anchors.centerIn: parent
            spacing: 14 * pair.u
            Glyph {
                anchors.verticalCenter: parent.verticalCenter
                label: backend.buttons.A || "A"
                fill: root.cBg
                ink: root.cAccent
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: pair.info.done || "Done"
                color: root.cBg
                font.family: root.sans
                font.pixelSize: 34 * pair.u
                font.bold: true
            }
        }
    }

    Column {
        id: rows
        objectName: "pairRows"
        x: icon.x + icon.width + 100 * pair.u
        y: icon.y
        width: parent.width - x - pair.margin
        spacing: 18 * pair.u
        Repeater {
            model: pair.pads
            delegate: Row {
                id: row
                objectName: "pairRow"
                required property var modelData
                spacing: 18 * pair.u
                Item {  // the player number, in a column of its own
                    id: badge
                    width: 64 * pair.u
                    height: 40 * pair.u
                    anchors.verticalCenter: parent.verticalCenter
                    Glyph {
                        anchors.centerIn: parent
                        visible: row.modelData.player !== ""  // still pairing: no number yet
                        label: row.modelData.player
                        fill: root.cAccent
                    }
                }
                Column {
                    width: rows.width - badge.width - row.spacing
                    Text {
                        width: parent.width
                        elide: Text.ElideRight
                        text: row.modelData.name
                        color: root.cFg
                        font.family: root.sans
                        font.pixelSize: 32 * pair.u
                    }
                    Text {
                        width: parent.width
                        elide: Text.ElideRight
                        text: row.modelData.status
                        color: root.tone(row.modelData.tone)
                        font.family: root.sans
                        font.pixelSize: 26 * pair.u
                    }
                }
            }
        }
    }
}
