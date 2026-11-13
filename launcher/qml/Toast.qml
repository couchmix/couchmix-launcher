// A notification at the top, in the milestone 014 design: a pill in the
// text's colour with the ground's for its words (as the hints' buttons
// are), centred in the top bar's free middle, between the wordmark and
// the time. It drops and fades in, and leaves the same way. The backend
// decides what it says and for how long (backend.toast, empty when
// there's none). A quiet one (news with nothing to do about it, like a pad
// that wasn't kept) is a raised step of the ground instead.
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
    // Level with the top bar (56 to 120 px), clear of the wordmark and the
    // time: 1040 px at most. Two lines at most, so it never reaches a
    // screen's title (from 160 px).
    y: 56 * u - offset
    width: Math.min(1040 * u, label.width + 64 * u)
    height: Math.max(64 * u, label.height + 26 * u)
    radius: Math.min(height / 2, 32 * u)
    color: quiet ? Theme.raised2 : Theme.text
    opacity: 0

    onTextChanged: {
        if (text !== "") {
            label.text = text
            quiet = backend.toastQuiet
            out.stop()
            if (root.frozen) {
                opacity = 1
                offset = 0
            } else {
                into.restart()
            }
        } else {
            into.stop()
            if (root.frozen) {
                opacity = 0
                offset = 40 * u
            } else {
                out.restart()
            }
        }
    }

    Connections {
        target: root
        function onFrozenChanged() {
            if (!root.frozen)
                return
            if (into.running) {
                into.stop()
                toast.opacity = 1
                toast.offset = 0
            }
            if (out.running) {
                out.stop()
                toast.opacity = 0
                toast.offset = 40 * toast.u
            }
        }
    }
    Component.onDestruction: {
        if (into.running)
            backend.anim("toast", false)
        if (out.running)
            backend.anim("toast", false)
    }

    FontMetrics {
        id: labelFm
        font: label.font
    }
    // A long one's two lines balanced: not a word left alone on the second.
    Text {
        id: label
        objectName: "toastText"
        anchors.centerIn: parent
        width: Theme.balanced(text, 976 * toast.u, labelFm)
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.Wrap
        maximumLineCount: 2
        elide: Text.ElideRight
        textFormat: Text.PlainText
        color: toast.quiet ? Theme.text : Theme.ground
        font.family: Theme.sans
        font.weight: Theme.semibold
        font.pixelSize: 28 * toast.u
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
