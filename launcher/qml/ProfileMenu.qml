import QtQuick

Fader {
    id: pm
    readonly property var info: backend.pmenu

    readonly property alias surfaceItem: panel

    SplitPane {
        id: panel
        sharedGlass: true
        objectName: "profileMenu"
        readonly property real portraitSize: 136 * u
        leading: Column {
            width: parent.width
            spacing: 8 * panel.u
            Repeater {
                model: ["Edit profile", "Linked accounts", "Change profile"]
                delegate: Ringed {
                    required property int index
                    required property string modelData
                    readonly property bool here: index === (pm.info.section || 0)
                    x: -focusOriginX
                    focusOriginX: 20 * panel.u
                    width: parent.width + focusOriginX
                    height: 84 * panel.u
                    focused: here && !pm.info.inside && root.tabFocus === ""
                    fill: focused ? Theme.focusTint : here ? Theme.glassRow : "transparent"
                    Text {
                        textFormat: Text.PlainText
                        x: parent.focusOriginX
                        anchors.verticalCenter: parent.verticalCenter
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * panel.u
                    }
                }
            }
        }
        trailing: Column {
            width: parent.width
            spacing: 20 * panel.u
            Text {
                textFormat: Text.PlainText
                visible: pm.info.section === 1
                text: pm.info.player || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * panel.u
            }
            Column {
                visible: pm.info.section === 1
                width: parent.width
                spacing: 12 * panel.u
                Repeater {
                    model: pm.info.linkedAccounts || []
                    delegate: Ringed {
                        required property int index
                        required property var modelData
                        width: parent.width
                        height: 84 * panel.u
                        focused: pm.info.inside === true && (pm.info.linkedRow || 0) === index && !root.modalOpen
                        fill: focused ? Theme.focusTint : Theme.glassRow
                        Text {
                            id: linkedAcctLabel
                            textFormat: Text.PlainText
                            anchors.left: parent.left
                            anchors.leftMargin: 28 * panel.u
                            anchors.right: linkedAcctDetail.left
                            anchors.rightMargin: 16 * panel.u
                            anchors.verticalCenter: parent.verticalCenter
                            elide: Text.ElideRight
                            text: modelData.label || ""
                            color: parent.labelColor
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 30 * panel.u
                        }
                        Text {
                            id: linkedAcctDetail
                            textFormat: Text.PlainText
                            anchors.right: parent.right
                            anchors.rightMargin: 28 * panel.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, parent.width * 0.44)
                            horizontalAlignment: Text.AlignRight
                            elide: Text.ElideRight
                            text: ((modelData.detail || "") !== "" ? (modelData.detail + "    ") : "") + "›"
                            color: parent.labelColor
                            font.family: Theme.sans
                            font.pixelSize: 28 * panel.u
                        }
                    }
                }
            }
            Column {
                id: editor
                visible: pm.info.section === 0
                width: parent.width
                spacing: 16 * panel.u
                property string mode: pm.info.editor || ""
                Row {
                    visible: editor.mode === "name"
                    spacing: 18 * panel.u
                    Avatar {
                        width: 60 * panel.u
                        art: pm.info.art || ""
                    }
                    Text {
                        textFormat: Text.PlainText
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Profile name"
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * panel.u
                    }
                }
                Column {
                    width: parent.width
                    spacing: 2 * panel.u
                    visible: editor.mode === ""
                    Repeater {
                        model: pm.info.deletable ? ["Name", "Avatar", "Delete profile"] : ["Name", "Avatar"]
                        delegate: Ringed {
                            id: row
                            required property string modelData
                            required property int index
                            width: editor.width
                            height: 84 * panel.u
                            focused: pm.info.inside === true && pm.info.editRow === index && !root.modalOpen
                            fill: focused ? Theme.focusTint : Theme.glassRow
                            Text {
                                textFormat: Text.PlainText
                                x: 26 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                text: row.modelData
                                color: row.index === 2 ? (row.focused ? Theme.focusWarning : Theme.coralOnPanel) : row.labelColor
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * panel.u
                            }
                            Avatar {
                                objectName: "editRowAvatar"
                                visible: row.index === 1
                                width: 52 * panel.u
                                art: pm.info.art || ""
                                anchors.right: rowValue.left
                                anchors.rightMargin: 14 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            Text {
                                textFormat: Text.PlainText
                                id: rowValue
                                anchors.right: parent.right
                                anchors.rightMargin: 26 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                text: row.index === 0 ? (pm.info.player || "") + "    ›" : row.index === 1 ? (pm.info.art || "") + "    ›" : ""
                                color: row.labelColor
                                font.family: Theme.sans
                                font.pixelSize: 28 * panel.u
                            }
                        }
                    }
                }
                Rectangle {
                    visible: editor.mode === "name"
                    width: parent.width
                    height: 74 * panel.u
                    radius: 16 * panel.u
                    color: pm.info.keyRow === -1 ? Theme.focusTint : Theme.glassRow
                    Text {
                        textFormat: Text.PlainText
                        x: 24 * panel.u
                        anchors.verticalCenter: parent.verticalCenter
                        text: (pm.info.before || "") + "│" + (pm.info.after || "")
                        color: pm.info.keyRow === -1 ? Theme.focusText : Theme.text
                        font.family: Theme.sans
                        font.pixelSize: 32 * panel.u
                    }
                }
                Item {
                    id: keys
                    visible: editor.mode === "name"
                    width: parent.width
                    height: 5 * 62 * panel.u
                    readonly property real unitW: width / 12
                    Repeater {
                        model: keys.visible ? backend.nameLayout : []
                        delegate: Ringed {
                            required property var modelData
                            x: modelData.col * keys.unitW
                            y: modelData.row * 62 * panel.u
                            width: modelData.span * keys.unitW - 7 * panel.u
                            height: 55 * panel.u
                            radius: 12 * panel.u
                            focused: pm.info.keyRow === modelData.row && pm.info.keyCol === modelData.col
                            fill: focused ? Theme.focusTint : Theme.glassRow
                            Text {
                                textFormat: Text.PlainText
                                anchors.centerIn: parent
                                text: parent.modelData.action === "done" ? "Save" : pm.info.shift ? parent.modelData.upper : parent.modelData.label
                                color: parent.labelColor
                                font.family: Theme.sans
                                font.pixelSize: 24 * panel.u
                                font.weight: Theme.semibold
                            }
                        }
                    }
                }
                Grid {
                    objectName: "profileAvatarGrid"
                    visible: editor.mode === "avatar"
                    width: parent.width
                    columns: 8
                    spacing: 12 * panel.u
                    Repeater {
                        model: editor.mode === "avatar" ? pm.info.avatars || [] : []
                        delegate: Item {
                            id: choice
                            required property string modelData
                            required property int index
                            readonly property bool current: index === pm.info.cursor
                            width: (editor.width - 7 * 12 * panel.u) / 8
                            height: 92 * panel.u
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: modelData
                            Accessible.focused: current
                            Accessible.checked: pm.info.art === modelData
                            Avatar {
                                id: avatar
                                anchors.centerIn: parent
                                width: 76 * panel.u
                                art: choice.modelData
                                transform: FocusLift { item: avatar; selected: choice.current; gain: 0.18 }
                            }
                        }
                    }
                }
                Text {
                    textFormat: Text.PlainText
                    visible: text.length > 0
                    text: pm.info.note || ""
                    color: Theme.text
                    font.family: Theme.sans
                    font.pixelSize: 24 * panel.u
                }
            }
            Grid {
                id: grid
                objectName: "profileGrid"
                visible: pm.info.section === 2
                width: parent.width
                columns: Math.min(pm.info.columns || 4, (pm.info.rows || []).length || 1)
                columnSpacing: 36 * panel.u
                rowSpacing: 44 * panel.u
                readonly property real cellWidth: (width - (columns - 1) * columnSpacing) / columns

                Repeater {
                    id: players
                    model: pm.info.rows || []
                    delegate: Item {
                        id: tile
                        required property int index
                        required property var modelData
                        readonly property bool adding: modelData.kind === "add"
                        readonly property bool focused: pm.info.inside === true && index === pm.info.focus && !root.modalOpen && root.tabFocus === ""
                        objectName: "profileTile"
                        readonly property int rowStart: index - index % grid.columns
                        readonly property int rowCount: Math.min(grid.columns, players.count - rowStart)
                        transform: Translate {
                            x: (grid.columns - tile.rowCount) * (grid.cellWidth + grid.columnSpacing) / 2
                        }
                        width: grid.cellWidth
                        height: caption.y + caption.height
                        Accessible.role: Accessible.Button
                        Accessible.name: modelData.label

                        Item {
                            id: portrait
                            anchors.horizontalCenter: parent.horizontalCenter
                            width: panel.portraitSize
                            height: width
                            transform: FocusLift {
                                item: portrait
                                selected: tile.focused
                                animate: pm.active && root.live
                                gain: 0.14
                            }

                            Avatar {
                                anchors.fill: parent
                                visible: !tile.adding
                                art: tile.modelData.art || ""
                            }
                            Rectangle {
                                anchors.centerIn: parent
                                visible: tile.adding
                                width: 112 * panel.u
                                height: width
                                radius: width / 2
                                color: tile.focused ? Theme.focusTint : Qt.alpha(Theme.text, 0.16)
                                Icon {
                                    anchors.centerIn: parent
                                    width: 88 * panel.u
                                    height: width
                                    path: Theme.icons.add
                                    color: tile.focused ? Theme.focusText : Theme.text
                                    stroke: 1.7
                                }
                            }
                        }

                        Rectangle {
                            id: caption
                            objectName: "profileCaption"
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: portrait.y + portrait.height + 22 * panel.u
                            width: Math.min(tile.width, Math.ceil(label.implicitWidth) + 2 + 40 * panel.u + tickSpace)
                            height: 54 * panel.u
                            radius: height / 2
                            readonly property real tickSpace: tile.modelData.check ? 32 * panel.u : 0
                            color: tile.focused ? Theme.focusTint : "transparent"

                            Icon {
                                visible: tile.modelData.check
                                x: 18 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                width: 24 * panel.u
                                height: width
                                path: Theme.icons.check
                                color: label.color
                            }
                            Text {
                                textFormat: Text.PlainText
                                id: label
                                objectName: "profileLabel"
                                x: 20 * panel.u + caption.tickSpace
                                width: caption.width - x - 20 * panel.u
                                anchors.verticalCenter: parent.verticalCenter
                                text: tile.modelData.label

                                elide: Text.ElideRight
                                color: tile.focused ? Theme.focusText : Theme.text
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 30 * panel.u
                            }
                        }
                    }
                }
            }
        }
    }
}
