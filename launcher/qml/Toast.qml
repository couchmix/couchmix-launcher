// A notification at the bottom of the screen: rises and fades in, and
// leaves the same way. The backend decides what it says and for how long
// (backend.toast, empty when there's none).
import QtQuick

Rectangle {
    id: toast
    property bool shown
    readonly property real u: root.u
    readonly property string text: backend.toast
    property real offset: 40 * u

    visible: shown && opacity > 0
    anchors.horizontalCenter: parent.horizontalCenter
    // Low, clear of every screen's content; over the button hints for the
    // few seconds it's up.
    y: parent.height - height - 36 * u + offset
    width: Math.min(parent.width - 240 * u, label.implicitWidth + 96 * u)
    height: label.implicitHeight + 40 * u
    radius: 24 * u
    color: "#2c3244"
    border.color: "#50ffffff"
    border.width: 2 * u
    opacity: 0

    onTextChanged: {
        if (text !== "") {
            label.text = text
            out.stop()
            into.restart()
        } else {
            into.stop()
            out.restart()
        }
    }

    Text {
        id: label
        anchors.centerIn: parent
        width: Math.min(implicitWidth, toast.parent.width - 336 * toast.u)
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.WordWrap
        maximumLineCount: 3
        elide: Text.ElideRight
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
}
