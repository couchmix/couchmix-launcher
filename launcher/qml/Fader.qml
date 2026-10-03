// A screen that fades in when it becomes the active one. Fades only while
// the content is on screen; otherwise it switches at once.
import QtQuick

Item {
    property bool active

    opacity: active ? 1 : 0
    visible: opacity > 0
    Behavior on opacity {
        enabled: root.live
        NumberAnimation {
            duration: root.fade
            easing.type: Easing.OutCubic
            onRunningChanged: backend.anim("screen", running)
        }
    }
}
