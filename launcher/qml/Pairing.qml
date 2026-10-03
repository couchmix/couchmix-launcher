// Pairing: what couchmix-bt says as it happens (looking, found, pairing,
// paired, or why not), with a pulse while it's looking.
import QtQuick

Fader {
    id: pair

    readonly property real u: root.u
    readonly property real margin: 120 * u
    readonly property var info: backend.pairing

    Text {
        x: pair.margin
        y: 48 * pair.u
        text: "Pair a controller"
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 56 * pair.u
        font.bold: true
    }

    PadIcon {
        id: icon
        x: pair.margin
        y: 220 * pair.u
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

    Column {
        x: icon.x + icon.width + 80 * pair.u
        y: 220 * pair.u
        width: parent.width - x - pair.margin
        spacing: 18 * pair.u
        Repeater {
            model: pair.info.lines || []
            delegate: Text {
                required property int index
                required property string modelData
                width: parent.width
                text: modelData
                color: index === 0 ? root.cFg : root.cDim
                font.family: root.sans
                font.pixelSize: (index === 0 ? 40 : 32) * pair.u
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
            }
        }
    }
}
