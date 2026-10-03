// A notification at the bottom of the screen: rises and fades in, stays
// four seconds, then goes the way it came.
import QtQuick

Rectangle {
    id: toast
    readonly property real u: root.u
    property real offset: 40 * u

    anchors.horizontalCenter: parent.horizontalCenter
    y: parent.height - height - 64 * u + offset
    width: Math.min(parent.width - 240 * u, label.implicitWidth + 96 * u)
    height: label.implicitHeight + 40 * u
    radius: 24 * u
    color: "#2a2f40"
    border.color: "#40ffffff"
    border.width: 2 * u
    opacity: 0

    function show(text) {
        label.text = text
        out.stop()
        into.restart()
        timer.restart()
    }

    Text {
        id: label
        anchors.centerIn: parent
        width: Math.min(implicitWidth, toast.parent.width - 336 * toast.u)
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.WordWrap
        color: "white"
        font.family: root.sans
        font.pixelSize: 34 * toast.u
    }

    ParallelAnimation {
        id: into
        onRunningChanged: backend.anim("toast", running)
        NumberAnimation { target: toast; property: "opacity"; to: 1; duration: 200; easing.type: Easing.OutCubic }
        NumberAnimation { target: toast; property: "offset"; to: 0; duration: 240; easing.type: Easing.OutCubic }
    }
    ParallelAnimation {
        id: out
        onRunningChanged: backend.anim("toast", running)
        NumberAnimation { target: toast; property: "opacity"; to: 0; duration: 200; easing.type: Easing.InCubic }
        NumberAnimation { target: toast; property: "offset"; to: 40 * toast.u; duration: 240; easing.type: Easing.InCubic }
    }
    Timer {
        id: timer
        interval: 4000
        onTriggered: out.restart()
    }
}
