// Name keyboard, avatar chooser and profile actions. Controller navigation lives in profiles.py.
import QtQuick

Fader {
    id: form

    readonly property real u: root.u
    readonly property real edge: 120 * u
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * gap) / 12
    readonly property real keyH: 72 * u
    readonly property var f: backend.pform
    readonly property bool shift: f.shift === true

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    RoomGlass {
        x: form.edge - padding
        y: heading.y - padding
        width: form.width - 2 * x
        height: (form.f.area === "avatars" ? avatarGrid.y + avatarGrid.height : keys.y + keys.height) + padding - y
    }

    Text {
        id: heading
        x: form.edge
        y: 160 * form.u
        textFormat: Text.PlainText
        text: form.f.area === "avatars" ? "Choose avatar" : form.f.title || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 48 * form.u
        font.letterSpacing: -0.48 * form.u
    }
    Item {
        anchors.fill: parent
        visible: form.f.area !== "avatars"
        Text {
            x: form.edge
            y: 222 * form.u
            textFormat: Text.PlainText
            text: form.f.line || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * form.u
        }

        Avatar {
            id: preview
            objectName: "profilePreview"
            x: form.edge
            y: 276 * form.u
            width: 96 * form.u
            art: (form.f.avatar || {}).art || ""

        }

        Rectangle {
            id: field
            objectName: "profileField"
            x: form.edge + 120 * form.u
            y: 276 * form.u
            width: form.width - 2 * form.edge - 120 * form.u
            height: 96 * form.u
            radius: 18 * form.u
            color: Theme.raised

            TextMetrics {
                id: before
                font: nameText.font
                text: form.f.before !== undefined ? form.f.before : (form.f.text || "").substring(0, form.f.cursor || 0)
            }
            Text {
                id: nameText
                x: 31 * form.u
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: form.f.text || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 36 * form.u
            }
            Rectangle {
                objectName: "caret"
                x: nameText.x + before.advanceWidth
                anchors.verticalCenter: parent.verticalCenter
                width: 3 * form.u
                height: 48 * form.u
                color: Theme.text
            }
        }

        // One line under the field: what went wrong, or what's happening.
        Item {
            id: note
            objectName: "profileNote"
            readonly property bool bad: form.f.tone === "bad"
            x: form.edge
            y: 388 * form.u
            width: form.width - 2 * form.edge
            height: 34 * form.u
            visible: (form.f.note || "") !== ""

            Icon {
                visible: note.bad
                anchors.verticalCenter: parent.verticalCenter
                width: 28 * form.u
                height: width
                path: note.bad ? Theme.icons.bad : ""
                color: Theme.coral
                stroke: 2.4
            }
            Text {
                x: note.bad ? 40 * form.u : 0
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x
                textFormat: Text.PlainText
                text: form.f.note || ""
                color: form.toneColor(form.f.tone)
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * form.u
                elide: Text.ElideRight
            }
        }

        Item {
            id: actions
            objectName: "profileActions"
            x: form.edge
            y: 440 * form.u
            width: form.width - 2 * form.edge
            height: 64 * form.u

            Rectangle {
                id: chooseAvatar
                width: avatarLabel.implicitWidth + 56 * form.u
                height: actions.height
                radius: height / 2
                color: Theme.raised
                Text {
                    id: avatarLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "Choose avatar"
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * form.u
                }
            }
            Rectangle {
                id: del
                objectName: "profileDelete"
                visible: form.f.deletable === true
                anchors.right: parent.right
                width: delText.implicitWidth + 64 * form.u
                height: actions.height
                radius: height / 2
                color: Theme.raised
                Text {
                    id: delText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "Delete profile"
                    color: Theme.coralOnPanel
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * form.u
                }
            }
        }

        Item {
            id: keys
            objectName: "profileKeys"
            x: form.edge
            y: 536 * form.u
            width: form.width - 2 * form.edge
            height: 5 * form.keyH + 4 * form.gap

            Repeater {
                model: backend.nameLayout
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool done: modelData.action === "done"
                    readonly property bool lit: modelData.action === "shift" && form.shift
                    readonly property bool word: modelData.label.length > 1
                    objectName: "key"
                    x: modelData.col * (form.colW + form.gap)
                    y: modelData.row * (form.keyH + form.gap)
                    width: modelData.span * form.colW + (modelData.span - 1) * form.gap
                    height: form.keyH
                    radius: 14 * form.u
                    color: done ? Theme.accent : lit ? Theme.text : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        width: parent.width - 16 * form.u
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        // Done reads Next in the first-time setup (f.done).
                        text: parent.done && form.f.done ? form.f.done
                              : form.shift ? parent.modelData.upper : parent.modelData.label
                        color: parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                        font.family: Theme.sans
                        font.weight: parent.done ? Theme.bold : Theme.semibold
                        font.pixelSize: (parent.word ? 28 : 34) * form.u
                    }
                }
            }
        }

        // The focus: the accent ring and, inside it, 5 px of ground over the
        // edge of what's focused, moving to the next one.
        Item {
            id: ring
            objectName: "profileFocus"
            readonly property string area: form.f.area || "keys"
            readonly property Item action: area === "avatar" ? chooseAvatar : area === "delete" ? del : null
            readonly property bool animate: form.active && root.live
            readonly property real r: area === "field" ? field.radius : action ? action.radius : 14 * form.u
            x: area === "field" ? field.x : action ? actions.x + action.x
               : keys.x + (form.f.col || 0) * (form.colW + form.gap)
            y: area === "field" ? field.y : action ? actions.y
               : keys.y + Math.max(0, form.f.row || 0) * (form.keyH + form.gap)
            width: area === "field" ? field.width : action ? action.width
                   : (form.f.span || 1) * form.colW + ((form.f.span || 1) - 1) * form.gap
            height: area === "field" ? field.height : action ? action.height : form.keyH
            Behavior on x { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
            Behavior on y { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
            Behavior on width { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }
            Behavior on height { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }

            Rectangle {
                x: -6 * form.u
                y: x
                width: parent.width + 12 * form.u
                height: parent.height + 12 * form.u
                radius: ring.r + 6 * form.u
                color: "transparent"
                border.width: 6 * form.u
                border.color: Theme.ring
            }
            Rectangle {
                anchors.fill: parent
                radius: ring.r
                color: "transparent"
                border.width: 5 * form.u
                border.color: Theme.ground
            }
        }
    }

    Grid {
        id: avatarGrid
        objectName: "avatarGrid"
        anchors.horizontalCenter: parent.horizontalCenter
        y: 270 * form.u
        columns: form.f.avatarColumns || 8
        spacing: 18 * form.u
        Repeater {
            model: form.f.avatars || []
            delegate: Item {
                id: choice
                required property int index
                required property string modelData
                readonly property bool current: index === form.f.avatarCursor
                Accessible.role: Accessible.RadioButton
                Accessible.name: modelData
                Accessible.focused: current
                Accessible.checked: (form.f.avatar || {}).art === modelData
                width: 184 * form.u
                height: 148 * form.u

                Avatar {
                    anchors.centerIn: parent
                    width: 102 * form.u
                    highlighted: choice.current
                    art: choice.modelData
                    scale: choice.current ? 1.18 : 1
                    Behavior on scale {
                        enabled: form.active && root.live
                        NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic }
                    }
                }
            }
        }
    }
}
