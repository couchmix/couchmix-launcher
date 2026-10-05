// A download's progress, as a tile's bar but on a panel's colour: value 0
// to 1, or -1 while the size isn't known yet, when a block sweeps across
// (and counts as a running animation).
import QtQuick

Rectangle {
    id: bar
    property real value: 0
    property bool live: true
    readonly property bool unknown: value < 0

    radius: height / 2
    color: Theme.raised
    clip: true

    Rectangle {
        visible: !bar.unknown
        height: parent.height
        width: Math.max(parent.height, parent.width * Math.min(1, bar.value))
        radius: parent.radius
        color: Theme.text
    }

    Rectangle {
        id: sweep
        visible: bar.unknown
        height: parent.height
        width: parent.width / 5
        radius: parent.radius
        color: Theme.text
        property real phase: 0
        x: (parent.width - width) * phase

        SequentialAnimation on phase {
            running: bar.unknown && bar.live && bar.visible
            loops: Animation.Infinite
            onRunningChanged: backend.anim("progress", running)
            Component.onDestruction: if (running) backend.anim("progress", false)
            NumberAnimation { from: 0; to: 1; duration: 900; easing.type: Easing.InOutSine }
            NumberAnimation { from: 1; to: 0; duration: 900; easing.type: Easing.InOutSine }
        }
    }
}
