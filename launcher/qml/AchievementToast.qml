// RetroAchievements unlock banner: slides in at the top-right corner with
// trophy emblem, achievement title, description, +N pts pill, and hardcore badge.
import QtQuick

Rectangle {
    id: banner
    property bool shown: true
    readonly property real u: root.u
    readonly property var info: backend.achievementToast || ({})
    readonly property bool active: info.visible === true && (info.title || "") !== ""
    property var kept: ({})
    property real slideX: 60 * u

    objectName: "achievementToast"
    visible: shown && opacity > 0
    anchors.right: parent.right
    anchors.rightMargin: 48 * u - slideX
    y: 44 * u
    width: 600 * u
    height: Math.max(124 * u, bodyCol.implicitHeight + 40 * u)
    radius: 22 * u
    color: Theme.raised
    border.width: 2 * u
    border.color: (kept.hardcore === true) ? Theme.accent : Theme.raised2
    opacity: 0

    onActiveChanged: {
        if (active) {
            kept = info
            outAnim.stop()
            if (root.frozen) {
                opacity = 1
                slideX = 0
            } else {
                inAnim.restart()
            }
        } else {
            inAnim.stop()
            if (root.frozen) {
                opacity = 0
                slideX = 60 * u
            } else {
                outAnim.restart()
            }
        }
    }

    onInfoChanged: {
        if (active) {
            kept = info
        }
    }

    Connections {
        target: root
        function onFrozenChanged() {
            if (!root.frozen)
                return
            if (inAnim.running) {
                inAnim.stop()
                banner.opacity = 1
                banner.slideX = 0
            }
            if (outAnim.running) {
                outAnim.stop()
                banner.opacity = 0
                banner.slideX = 60 * banner.u
            }
        }
    }

    Component.onDestruction: {
        if (inAnim.running)
            backend.anim("achToast", false)
        if (outAnim.running)
            backend.anim("achToast", false)
    }

    // Trophy emblem badge
    Rectangle {
        id: emblem
        x: 22 * banner.u
        anchors.verticalCenter: parent.verticalCenter
        width: 76 * banner.u
        height: 76 * banner.u
        radius: 18 * banner.u
        color: Theme.ground
        border.width: 2 * banner.u
        border.color: (banner.kept.hardcore === true) ? Theme.accent : Theme.raised2

        Image {
            anchors.fill: parent
            anchors.margins: 6 * banner.u
            visible: (banner.kept.badge_url || "") !== ""
            source: banner.kept.badge_url || ""
            fillMode: Image.PreserveAspectFit
            asynchronous: true
        }

        Text {
            anchors.centerIn: parent
            visible: (banner.kept.badge_url || "") === ""
            textFormat: Text.PlainText
            text: "★"
            color: Theme.accent
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 40 * banner.u
        }
    }

    Column {
        id: bodyCol
        x: emblem.x + emblem.width + 20 * banner.u
        anchors.verticalCenter: parent.verticalCenter
        width: banner.width - x - 24 * banner.u
        spacing: 6 * banner.u

        Row {
            width: parent.width
            spacing: 10 * banner.u

            Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: "ACHIEVEMENT UNLOCKED"
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 18 * banner.u
                font.letterSpacing: 1.0 * banner.u
            }

            Rectangle {
                visible: (banner.kept.points || 0) > 0
                anchors.verticalCenter: parent.verticalCenter
                height: 28 * banner.u
                width: ptsText.implicitWidth + 18 * banner.u
                radius: 14 * banner.u
                color: Theme.focusTint
                Text {
                    id: ptsText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "+" + (banner.kept.points || 0) + " pts"
                    color: Theme.focusText
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 18 * banner.u
                }
            }

            Rectangle {
                visible: banner.kept.hardcore === true
                anchors.verticalCenter: parent.verticalCenter
                height: 28 * banner.u
                width: hcText.implicitWidth + 16 * banner.u
                radius: 14 * banner.u
                color: Theme.ground
                border.width: 1.5 * banner.u
                border.color: Theme.accent
                Text {
                    id: hcText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "HC"
                    color: Theme.accent
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 16 * banner.u
                }
            }
        }

        Text {
            objectName: "achievementTitle"
            width: parent.width
            elide: Text.ElideRight
            maximumLineCount: 1
            textFormat: Text.PlainText
            text: banner.kept.title || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 28 * banner.u
        }

        Text {
            objectName: "achievementDescription"
            visible: (banner.kept.description || "") !== ""
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: banner.kept.description || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 22 * banner.u
        }
    }

    ParallelAnimation {
        id: inAnim
        onRunningChanged: backend.anim("achToast", running)
        NumberAnimation { target: banner; property: "opacity"; to: 1; duration: 220; easing.type: Easing.OutCubic }
        NumberAnimation { target: banner; property: "slideX"; to: 0; duration: 260; easing.type: Easing.OutCubic }
    }

    ParallelAnimation {
        id: outAnim
        onRunningChanged: backend.anim("achToast", running)
        NumberAnimation { target: banner; property: "opacity"; to: 0; duration: 200; easing.type: Easing.InCubic }
        NumberAnimation { target: banner; property: "slideX"; to: 60 * banner.u; duration: 240; easing.type: Easing.InCubic }
    }
}
