import QtQuick

Fader {
    id: pm
    readonly property var info: backend.pmenu

    WidePane {
        id: panel
        objectName: "profileMenu"
        contentBottom: contentTop + grid.height

        Grid {
            id: grid
            x: panel.horizontalPadding
            y: panel.padding
            width: panel.width - 2 * x
            columns: pm.info.columns || 1
            columnSpacing: 36 * panel.u
            rowSpacing: 44 * panel.u

            Repeater {
                model: pm.info.rows || []
                delegate: Item {
                    id: tile
                    required property int index
                    required property var modelData
                    readonly property bool adding: modelData.kind === "add"
                    readonly property bool focused: index === pm.info.focus && !root.modalOpen && root.tabFocus === ""
                    objectName: "profileTile"
                    width: (grid.width - (grid.columns - 1) * grid.columnSpacing) / grid.columns
                    height: caption.y + caption.height
                    Accessible.role: Accessible.Button
                    Accessible.name: modelData.label

                    Item {
                        id: portrait
                        anchors.horizontalCenter: parent.horizontalCenter
                        y: 14 * panel.u
                        width: 170 * panel.u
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
                            width: 140 * panel.u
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
                            id: label
                            objectName: "profileLabel"
                            x: 20 * panel.u + caption.tickSpace
                            width: caption.width - x - 20 * panel.u
                            anchors.verticalCenter: parent.verticalCenter
                            text: tile.modelData.label
                            textFormat: Text.PlainText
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
