// A notification at the top of the screen: drops and fades in, and
// leaves the same way. The backend decides what it says and for how long
// (backend.toast, empty when there's none). A quiet one (news with nothing
// to do about it, like a pad that wasn't kept) is drawn dimmer.
import QtQuick

Rectangle {
    id: toast
    property bool shown
    readonly property real u: root.u
    readonly property string text: backend.toast
    property real offset: 40 * u
    property bool quiet: false  // the shown toast's, kept while it leaves

    visible: shown && opacity > 0
    anchors.horizontalCenter: parent.horizontalCenter
    // At the top, between each screen's title and the header's right end:
    // the one band no screen uses. It drops in from above.
    y: 26 * u - offset
    width: Math.min(1060 * u, label.implicitWidth + 96 * u)  // clear of the titles
    height: label.implicitHeight + 40 * u
    radius: 24 * u
    color: quiet ? "#20242f" : "#2c3244"
    border.color: quiet ? "#24ffffff" : "#50ffffff"
    border.width: 2 * u
    opacity: 0

    onTextChanged: {
        if (text !== "") {
            label.text = text
            quiet = backend.toastQuiet
            out.stop()
            into.restart()
        } else {
            into.stop()
            out.restart()
        }
    }

    Text {
        id: label
        objectName: "toastText"
        anchors.centerIn: parent
        width: Math.min(implicitWidth, 964 * toast.u)
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        maximumLineCount: 3
        elide: Text.ElideRight
        color: toast.quiet ? root.cDim : "white"
        font.family: root.sans
        font.pixelSize: (toast.quiet ? 30 : 34) * toast.u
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
