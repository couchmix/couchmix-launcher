// All input positions share the shell's 920 × 540 coordinate system. The
// parent scales this entire item, including cap travel and printed legends.
import QtQuick
import "ControllerMesh.js" as Mesh

Item {
    id: pad
    required property var state
    readonly property var labels: state.labels || ({})
    readonly property var held: state.held || []
    readonly property real leftPull: state.lt || 0
    readonly property real rightPull: state.rt || 0
    readonly property real pull: Math.max(leftPull, rightPull)
    property bool rearView: false
    property real pitch: rearView ? 54 : 0
    readonly property real radians: pitch * Math.PI / 180
    readonly property real cosine: Math.cos(radians)
    readonly property real sine: Math.sin(radians)
    objectName: "controllerModel"

    function updatePose() {
        if (pull >= 0.06) rearView = true
        else if (pull <= 0.025) rearView = false
    }
    onPullChanged: updatePose()
    Component.onCompleted: updatePose()
    Behavior on pitch {
        enabled: root.live
        NumberAnimation { duration: 290; easing.type: Easing.InOutCubic }
    }

    width: 920
    height: 540

    function art(part, pressed) {
        return "../assets/controller/" + part + (pressed ? "-pressed" : "") + ".png"
    }

    Canvas {
        id: casework
        anchors.fill: parent
        antialiasing: true
        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            Mesh.draw(ctx, Mesh.body, pad.cosine, pad.sine, 0, 0, true)
            Mesh.port(ctx, pad.cosine, pad.sine)
        }
        Connections {
            target: pad
            function onPitchChanged() { casework.requestPaint() }
        }
    }

    component ShoulderPair: Item {
        id: pair
        required property bool rear
        readonly property real leftLevel: rear ? pad.leftPull : Number(pad.held.indexOf("lb") >= 0)
        readonly property real rightLevel: rear ? pad.rightPull : Number(pad.held.indexOf("rb") >= 0)
        width: pad.width
        height: 230
        Canvas {
            id: surfaces
            anchors.fill: parent
            antialiasing: true
            onPaint: {
                const ctx = getContext("2d")
                ctx.reset()
                const parts = pair.rear ? Mesh.triggers : Mesh.bumpers
                for (let side=0; side<2; ++side) {
                    const amount = side === 0 ? pair.leftLevel : pair.rightLevel
                    Mesh.draw(ctx, parts[side], pad.cosine, pad.sine, amount, pair.rear ? amount : 0, false)
                }
            }
            Connections {
                target: pad
                function onPitchChanged() { surfaces.requestPaint() }
            }
            Connections {
                target: pair
                function onLeftLevelChanged() { surfaces.requestPaint() }
                function onRightLevelChanged() { surfaces.requestPaint() }
            }
        }
        Repeater {
            model: 2
            Text {
                required property int index
                objectName: "testKey"
                readonly property color faceColor: Qt.rgba((52+177*amount)/255, (46+63*amount)/255,
                                                          (42+5*amount)/255, 1)
                readonly property real amount: index === 0 ? pair.leftLevel : pair.rightLevel
                readonly property real hingeAngle: pair.rear ? amount * Math.PI/10 : 0
                readonly property var anchor3D: pair.rear
                    ? Mesh.hinge(Mesh.triggerY, -94, Math.cos(hingeAngle), Math.sin(hingeAngle))
                    : [Mesh.bumperY + 1, -10]
                readonly property real centerX: pair.rear ? Mesh.triggerX : Mesh.bumperX
                x: (index === 0 ? centerX : pad.width - centerX) - width/2
                y: Mesh.screenY(anchor3D[0], anchor3D[1], pad.cosine, pad.sine) - height/2
                text: pad.labels[pair.rear ? (index === 0 ? "lt" : "rt") : (index === 0 ? "lb" : "rb")] || ""
                textFormat: Text.PlainText
                color: amount >= 0.72 ? "#110b07" : "#fff9ef"
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: pair.rear ? 17 : 18
            }
        }
    }

    ShoulderPair { rear: true }

    component Cap: Item {
        id: cap
        required property string input
        required property point center
        property string part: "button"
        property int typeSize: 25
        property bool socket: true
        readonly property bool on: pad.held.indexOf(input) >= 0
        readonly property string symbol: input === "guide" ? Theme.icons.home
                                              : legend === "≡" ? Theme.icons.menu : ""
        readonly property string legend: pad.labels[input] || ""
        readonly property color ink: on ? "#21160f" : "#fff4de"
        // Representative face tone directly under the legend.
        readonly property color faceColor: on ? "#ee8349" : "#393431"
        objectName: "testKey"
        x: center.x - width / 2
        y: center.y - height / 2
        width: 55
        height: 55

        readonly property real lift: ((part === "stick" ? 17 : part === "button" ? 7 : 4) - (on ? 2 : 0)) * Math.tan(pad.radians)
        Rectangle {
            visible: cap.socket
            x: -1; y: 2
            width: parent.width + 2; height: parent.height
            radius: height / 2
            color: "#53453b"
        }
        Rectangle {
            visible: cap.lift > 0.3
            x: 1; width: cap.width - 2
            height: cap.height + cap.lift
            radius: cap.height / 2
            gradient: Gradient {
                GradientStop { position: 0; color: "#1e1a18" }
                GradientStop { position: 0.45; color: "#5e5349" }
                GradientStop { position: 1; color: "#29241f" }
            }
        }
        Image {
            x: cap.on ? 1 : 0
            y: cap.lift + (cap.on ? 1 : 0)
            width: parent.width - 2*x
            height: parent.height - 2*x
            source: pad.art(cap.part, cap.on)
            mipmap: true
        }
        Text {
            visible: !cap.symbol
            anchors.centerIn: parent
            anchors.verticalCenterOffset: cap.lift
            width: parent.width - 8
            horizontalAlignment: Text.AlignHCenter
            textFormat: Text.PlainText
            text: cap.legend
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: cap.typeSize
            minimumPixelSize: 13
            fontSizeMode: Text.HorizontalFit
            color: cap.ink
        }
        Icon {
            visible: !!cap.symbol
            anchors.centerIn: parent
            anchors.verticalCenterOffset: cap.lift
            width: 21; height: 21
            path: cap.symbol
            color: cap.ink
        }
    }

    component Stick: Item {
        required property string input
        required property point center
        required property real horizontal
        required property real vertical
        id: stick
        // SDL reports each axis independently. Keep diagonal motion inside
        // the round travel gate, including pads with square axis ranges.
        readonly property real magnitude: Math.max(1, Math.sqrt(horizontal * horizontal + vertical * vertical))
        x: center.x - width / 2
        y: center.y - height / 2
        width: 130
        height: 130
        Rectangle {
            anchors.fill: parent
            radius: width / 2
            gradient: Gradient {
                GradientStop { position: 0; color: "#191614" }
                GradientStop { position: 0.55; color: "#302a24" }
                GradientStop { position: 1; color: "#574b3f" }
            }
        }
        Cap {
            input: stick.input
            part: "stick"
            socket: false
            width: 107; height: 107
            center: Qt.point(stick.width / 2 + 11 * stick.horizontal / stick.magnitude,
                             stick.height / 2 + 11 * stick.vertical / stick.magnitude)
            typeSize: 21
        }
    }

    Item {
        id: face
        width: pad.width
        height: pad.height
        y: Mesh.screenY(0, 0, pad.cosine, pad.sine)
        transform: Scale { yScale: pad.cosine }

        Image {
            anchors.centerIn: parent
            width: 878
            height: 510
            source: pad.art("shell", false)
            fillMode: Image.PreserveAspectFit
            mipmap: true
        }

        Stick { input: "ls"; center: Qt.point(228, 188); horizontal: pad.state.lx || 0; vertical: pad.state.ly || 0 }
        Stick { input: "rs"; center: Qt.point(584, 280); horizontal: pad.state.rx || 0; vertical: pad.state.ry || 0 }

        Item {
            id: dpad
            x: 336 - width / 2
            y: 280 - height / 2
            width: 130
            height: width
            readonly property real lift: 6 * Math.tan(pad.radians)
            Image { anchors.fill: parent; source: pad.art("dpad", false); mipmap: true }
            Image { y: dpad.lift; width: parent.width; height: parent.height; source: pad.art("dpad", false); mipmap: true }
            // Light only the arm being pushed. Adjacent directions can be held together.
            Repeater {
                model: ["up", "right", "down", "left"]
                Item {
                    required property int index
                    required property string modelData
                    visible: pad.held.indexOf(modelData) >= 0
                    x: [40, 85, 40, 0][index]
                    y: dpad.lift + [0, 40, 85, 40][index]
                    width: [50, 45, 50, 45][index]
                    height: [45, 50, 45, 50][index]
                    clip: true
                    Image {
                        x: -parent.x; y: dpad.lift - parent.y
                        width: dpad.width; height: dpad.height
                        source: pad.art("dpad", true)
                        mipmap: true
                    }
                }
            }
        }

        // SDL positions stay fixed; the connected controller supplies the legends.
        Cap { input: "y"; center: Qt.point(692, 132) }
        Cap { input: "x"; center: Qt.point(636, 188) }
        Cap { input: "b"; center: Qt.point(748, 188) }
        Cap { input: "a"; center: Qt.point(692, 244) }

        Cap { input: "back"; center: Qt.point(383, 188); part: "bumper"; width: 67; height: 30; typeSize: 17 }
        Cap { input: "guide"; center: Qt.point(460, 188); part: "bumper"; width: 70; height: 30; typeSize: 17 }
        Cap { input: "start"; center: Qt.point(537, 188); part: "bumper"; width: 67; height: 30; typeSize: 17 }
    }

    ShoulderPair { rear: false }
}
