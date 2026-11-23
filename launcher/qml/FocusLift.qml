// Scale around the center so changing focus never moves adjacent controls.
import QtQuick

Scale {
    id: lift
    required property Item item
    required property bool selected
    property bool animate: item.visible && root.live
    property real gain: Math.min(0.09, 20 * root.u / Math.max(1, item.width))
    // Limit how far wide rows can travel into their gutter.
    property real pulseGain: Math.min(root.focusPulseAmount, 18 * root.u / Math.max(1, item.width))
    property real emphasis: selected ? 1 : 0
    property real phase: 0
    origin.x: item.width / 2
    origin.y: item.height / 2
    xScale: 1 + emphasis * (gain + (pulse.running ? pulseGain * phase : 0))
    yScale: xScale

    Behavior on emphasis {
        enabled: lift.animate
        NumberAnimation {
            id: motion
            duration: lift.selected ? 330 : Theme.quick
            easing.type: lift.selected ? Easing.OutBack : Easing.OutCubic
            easing.overshoot: 1.8
            onRunningChanged: backend.anim("focus", running)
        }
    }

    SequentialAnimation on phase {
        id: pulse
        running: lift.animate && lift.item.enabled && lift.pulseGain > 0 && (lift.selected || lift.emphasis > 0)
        loops: Animation.Infinite
        NumberAnimation { from: 0; to: 1; duration: 900; easing.type: Easing.InOutSine }
        NumberAnimation { from: 1; to: 0; duration: 900; easing.type: Easing.InOutSine }
        onRunningChanged: backend.anim("focusPulse", running)
    }
    onAnimateChanged: if (!animate && motion.running) motion.complete()
    Component.onDestruction: {
        if (motion.running) backend.anim("focus", false)
        if (pulse.running) backend.anim("focusPulse", false)
    }
}
