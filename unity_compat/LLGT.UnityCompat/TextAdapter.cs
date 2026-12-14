// SPDX-License-Identifier: MIT
using System;
using System.Reflection;

namespace LLGT.UnityCompat
{
    internal struct RevealSnapshot
    {
        internal int Revealed;
        internal int Last;
        internal float Progress;
        internal bool Revealing;

        internal int MapTo(int last)
        {
            if (last < 0 || Revealed < 0 || Progress <= 0f) return -1;
            if (Revealed >= Last || Progress >= 1f) return last;
            double fraction = (Revealed + 1d) / (Last + 1d);
            int mapped = Math.Max(0, (int)Math.Round(fraction * (last + 1d)) - 1);
            return Math.Min(Revealing && last > 0 ? last - 1 : last, mapped);
        }
    }

    internal sealed class TextAdapter
    {
        internal readonly Type Type;
        internal readonly MethodInfo OwnerSetter;
        internal readonly MethodInfo RenderedSetter;
        internal readonly MethodInfo GeometryCommit;
        internal readonly MethodInfo ForceMesh;
        internal readonly object[] ForceMeshArguments;
        internal readonly MethodInfo IndicatorPosition;
        private readonly PropertyInfo text;
        private readonly FieldInfo textField;
        private readonly PropertyInfo index;
        private readonly PropertyInfo last;
        private readonly PropertyInfo progress;
        private readonly PropertyInfo revealing;
        private readonly MethodInfo active;
        private readonly MethodInfo updateClip;
        private readonly MethodInfo applyClip;
        private readonly FieldInfo lineClip;
        private readonly FieldInfo charClip;
        private readonly FieldInfo fadeWidth;
        private readonly FieldInfo slant;
        private readonly FieldInfo priorEdge;
        private readonly FieldInfo priorFade;
        private readonly FieldInfo rectX;
        private readonly FieldInfo rectZ;
        private readonly PropertyInfo rightToLeft;
        private readonly FieldInfo startChar;
        private readonly FieldInfo invalidChar;
        private readonly MethodInfo visibleChar;
        private readonly PropertyInfo textInfo;
        private readonly FieldInfo characters;
        private readonly FieldInfo materials;
        private readonly PropertyInfo generator;
        private readonly FieldInfo generatedText;
        private readonly FieldInfo hasGenerated;
        private readonly FieldInfo dirty;
        private readonly FieldInfo layoutDirty;

        internal TextAdapter(Type type, bool tmp)
        {
            Type = type;
            text = Reflection.Require(Reflection.Property(type, "text"), "text");
            RenderedSetter = Reflection.Require(text.GetSetMethod(true), "text setter");
            textField = Reflection.Field(type, tmp ? "m_text" : "m_Text");
            OwnerSetter = Reflection.Require(
                (tmp ? Reflection.Method(type, "SetTextToReveal", typeof(string)) : null) ??
                Reflection.Method(type, "set_Text", typeof(string)), "Naninovel Text setter");

            index = Reflection.Require(Reflection.Property(type,
                tmp ? "LastRevealedCharIndex" : "LastRevealedVisibleCharIndex"), "revealed index");
            Reflection.Require(index.GetSetMethod(true), "revealed index setter");
            last = Reflection.Require(Reflection.Property(type, tmp ? "LastCharIndex" : "LastVisibleCharIndex"),
                "last index");
            progress = Reflection.Require(Reflection.Property(type, "RevealProgress"), "RevealProgress");
            revealing = Reflection.Property(type, "Revealing");
            active = Reflection.Method(type, "IsActive");

            updateClip = Reflection.Require(Reflection.Method(type, "UpdateClipRects"), "UpdateClipRects");
            lineClip = Reflection.Require(Reflection.Field(type, "curLineClipRect"), "curLineClipRect");
            charClip = Reflection.Require(Reflection.Field(type, "curCharClipRect"), "curCharClipRect");
            fadeWidth = Reflection.Require(Reflection.Field(type, "curCharFadeWidth"), "curCharFadeWidth");
            slant = Reflection.Require(Reflection.Field(type, "curCharSlantAngle"), "curCharSlantAngle");
            priorEdge = Reflection.Field(type, tmp ? "lastCharClipPos" : "lastCharClipRectX");
            priorFade = Reflection.Field(type, "lastCharFadeWidth");
            rectX = Reflection.Require(Reflection.Field(charClip.FieldType, "x"), "clip rect x");
            rectZ = Reflection.Field(charClip.FieldType, "z");
            rightToLeft = tmp ? Reflection.Property(type, "isRightToLeftText") : null;
            applyClip = Reflection.Require(Reflection.Method(type, "SetMaterialProperties", lineClip.FieldType,
                charClip.FieldType, typeof(float), typeof(float)), "SetMaterialProperties");
            IndicatorPosition = Reflection.Method(type, "GetLastRevealedCharPosition");
            startChar = Reflection.Field(type, "revealStartChar");

            if (tmp)
            {
                GeometryCommit = Reflection.Require(Reflection.Method(type, "OnPreRenderCanvas"), "OnPreRenderCanvas");
                for (int count = 2; count >= 0; --count)
                {
                    var parameters = new Type[count];
                    var arguments = new object[count];
                    for (int i = 0; i < count; ++i)
                    {
                        parameters[i] = typeof(bool);
                        arguments[i] = false;
                    }
                    ForceMesh = Reflection.Method(type, "ForceMeshUpdate", parameters);
                    if (ForceMesh != null)
                    {
                        ForceMeshArguments = arguments;
                        break;
                    }
                }
                Reflection.Require(ForceMesh, "ForceMeshUpdate");
                dirty = Reflection.Field(type, "m_havePropertiesChanged");
                layoutDirty = Reflection.Field(type, "m_isLayoutDirty");
                textInfo = Reflection.Property(type, "textInfo");
                if (textInfo != null) characters = Reflection.Field(textInfo.PropertyType, "characterInfo");
                invalidChar = Reflection.Field(type, "invalidChar");
                materials = Reflection.Field(type, "cachedFontMaterials");
            }
            else
            {
                Type canvasUpdate = Reflection.Require(text.DeclaringType.Assembly.GetType("UnityEngine.UI.CanvasUpdate"),
                    "CanvasUpdate");
                GeometryCommit = Reflection.Require(Reflection.Method(type, "Rebuild", canvasUpdate), "Rebuild");
                generator = Reflection.Property(type, "cachedTextGenerator");
                if (generator != null)
                {
                    generatedText = Reflection.Field(generator.PropertyType, "m_LastString");
                    hasGenerated = Reflection.Field(generator.PropertyType, "m_HasGenerated");
                }
                visibleChar = Reflection.Method(type, "GetVisibleCharAt", typeof(int));
                if (startChar != null) invalidChar = Reflection.Field(startChar.FieldType, "Invalid");
            }
        }

        internal string ReadText(object target)
        {
            // Reading the backing field also works with XUnity's optional text getter hook.
            return (string)(textField == null ? text.GetValue(target, null) : textField.GetValue(target));
        }

        internal RevealSnapshot Capture(object target)
        {
            return new RevealSnapshot
            {
                Revealed = (int)index.GetValue(target, null),
                Last = (int)last.GetValue(target, null),
                Progress = (float)progress.GetValue(target, null),
                Revealing = revealing != null && (bool)revealing.GetValue(target, null)
            };
        }

        internal bool LayoutIsCurrent(object target, string rendered)
        {
            if (active != null && !(bool)active.Invoke(target, null)) return false;
            if (dirty != null && (bool)dirty.GetValue(target)) return false;
            if (layoutDirty != null && (bool)layoutDirty.GetValue(target)) return false;
            if (generatedText != null)
            {
                object info = generator.GetValue(target, null);
                return info != null && (hasGenerated == null || (bool)hasGenerated.GetValue(info)) &&
                    String.Equals((string)generatedText.GetValue(info), rendered ?? "", StringComparison.Ordinal);
            }
            return true;
        }

        internal int Reconcile(object target, RevealSnapshot before)
        {
            int newLast = (int)last.GetValue(target, null);
            int newIndex = before.MapTo(newLast);

            // Naninovel's animated setters can short-circuit when the numeric index is unchanged.
            index.SetValue(target, newIndex, null);
            RefreshRevealStart(target, newIndex);
            updateClip.Invoke(target, null);
            object characterRect = charClip.GetValue(target);
            object fade = newIndex < 0 ? 0f : fadeWidth.GetValue(target);
            if (newIndex < 0) fadeWidth.SetValue(target, fade);
            if (priorEdge != null)
            {
                bool rtl = rectZ != null && rightToLeft != null && (bool)rightToLeft.GetValue(target, null);
                priorEdge.SetValue(target, (rtl ? rectZ : rectX).GetValue(characterRect));
            }
            if (priorFade != null) priorFade.SetValue(target, fade);
            if (materials != null) materials.SetValue(target, null);
            applyClip.Invoke(target, new[] { lineClip.GetValue(target), characterRect, fade, slant.GetValue(target) });
            return newIndex;
        }

        private void RefreshRevealStart(object target, int newIndex)
        {
            if (startChar == null) return;
            if (newIndex < 0)
            {
                if (invalidChar != null) startChar.SetValue(target, invalidChar.GetValue(null));
            }
            else if (visibleChar != null)
                startChar.SetValue(target, visibleChar.Invoke(target, new object[] { newIndex }));
            else if (characters != null)
            {
                object info = textInfo.GetValue(target, null);
                var buffer = info == null ? null : (Array)characters.GetValue(info);
                if (buffer != null && newIndex < buffer.Length)
                    startChar.SetValue(target, buffer.GetValue(newIndex));
            }
        }
    }
}
