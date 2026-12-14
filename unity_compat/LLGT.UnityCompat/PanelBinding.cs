// SPDX-License-Identifier: MIT
using System;
using System.Reflection;

namespace LLGT.UnityCompat
{
    internal sealed class PanelBinding
    {
        private readonly Type type;
        private readonly PropertyInfo revealable;
        private readonly PropertyInfo indicator;
        private readonly PropertyInfo positionOverText;
        private readonly PropertyInfo visible;
        private readonly PropertyInfo rectTransform;
        private readonly PropertyInfo position;
        private readonly MethodInfo toVector3;
        private readonly MethodInfo findParent;

        internal PanelBinding(Type type, HarmonyBinding harmony)
        {
            this.type = type;
            revealable = Reflection.Require(Reflection.Property(type, "RevealableText"), "panel RevealableText");
            indicator = Reflection.Require(Reflection.Property(type, "InputIndicator"), "panel InputIndicator");
            positionOverText = Reflection.Require(Reflection.Property(type, "PositionIndicatorOverText"),
                "panel PositionIndicatorOverText");
            visible = Reflection.Require(Reflection.Property(indicator.PropertyType, "Visible"), "indicator Visible");
            rectTransform = Reflection.Require(Reflection.Property(indicator.PropertyType, "RectTransform"),
                "indicator RectTransform");
            position = Reflection.Require(Reflection.Property(rectTransform.PropertyType, "position"), "position");
            Type vector2 = Reflection.Require(Reflection.Method(revealable.PropertyType,
                "GetLastRevealedCharPosition"), "indicator position source").ReturnType;
            toVector3 = Reflection.Require(Reflection.Method(vector2, "op_Implicit", vector2) ??
                Reflection.Method(position.PropertyType, "op_Implicit", vector2), "Vector2 to Vector3");
            findParent = Reflection.Method(type, "GetComponentInParent", typeof(Type));
            harmony.Add(
                new Hooks(Reflection.Method(type, "Awake"), null, "RegisterPanel", null),
                new Hooks(Reflection.Method(type, "SetWaitForInputIndicatorVisible", typeof(bool)),
                    "RegisterPanel", null, null));
        }

        internal object GetText(object panel) { return revealable.GetValue(panel, null); }

        internal void Reposition(TextState state, object text)
        {
            object panel = state.Panel == null ? null : state.Panel.Target;
            if (panel == null && findParent != null)
                panel = findParent.Invoke(text, new object[] { type });
            if (panel == null || !ReferenceEquals(GetText(panel), text) ||
                !(bool)positionOverText.GetValue(panel, null) || state.Adapter.IndicatorPosition == null) return;

            object current = indicator.GetValue(panel, null);
            if (current == null || !(bool)visible.GetValue(current, null)) return;
            object rect = rectTransform.GetValue(current, null);
            if (rect == null) return;
            object point = state.Adapter.IndicatorPosition.Invoke(text, null);
            position.SetValue(rect, toVector3.Invoke(null, new[] { point }), null);
        }
    }
}
