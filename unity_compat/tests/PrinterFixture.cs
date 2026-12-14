// SPDX-License-Identifier: MIT
using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using UnityEngine;

namespace UnityEngine
{
    public struct Vector2
    {
        public readonly float x, y;
        public Vector2(float x, float y) { this.x = x; this.y = y; }
        public static implicit operator Vector3(Vector2 v) { return new Vector3(v.x, v.y, 0); }
    }

    public struct Vector3
    {
        public readonly float x, y, z;
        public Vector3(float x, float y, float z) { this.x = x; this.y = y; this.z = z; }
    }

    public struct Vector4
    {
        public readonly float x, y, z, w;
        public Vector4(float x, float y, float z, float w) { this.x = x; this.y = y; this.z = z; this.w = w; }
    }

    public class RectTransform
    {
        public Vector3 position { get; set; }
    }
}

namespace Fixtures
{
    public sealed class Layout
    {
        private static readonly Dictionary<string, Layout> Texts = new Dictionary<string, Layout>();
        internal readonly int FirstRow;
        internal readonly int Count;
        internal readonly int Width;

        private Layout(int count, int firstRow, int width)
        {
            Count = count;
            FirstRow = firstRow;
            Width = width;
        }

        public static void Register(string text, int firstRow, int width)
        {
            Texts[text] = new Layout(text.Length, firstRow, width);
        }

        internal static Layout ForText(string text)
        {
            Layout layout;
            return Texts.TryGetValue(text, out layout) ? layout : new Layout(text.Length, text.Length, 1);
        }
    }

    public abstract class PrinterText : Naninovel.UI.IRevealableText
    {
        protected Vector4 curLineClipRect;
        protected Vector4 curCharClipRect;
        protected float curCharFadeWidth;
        protected float curCharSlantAngle;
        private Layout layout = Layout.ForText("");

        public bool Available = true;
        public Action<string> DuringWrite;
        public Vector4 MaterialLine { get; private set; }
        public Vector4 MaterialChar { get; private set; }
        public int MaterialUpdates { get; private set; }
        public abstract int Index { get; protected set; }
        protected int Last { get { return layout.Count - 1; } }
        public bool Revealing { get; set; }
        public float RevealProgress
        {
            get { return Index < 0 ? 0 : Last == 0 ? 1 : Math.Min(1, (float)Index / Last); }
        }

        public abstract string Text { get; set; }
        public abstract string Rendered { get; set; }
        public abstract void Render();

        public bool IsActive() { return Available; }
        public object GetComponentInParent(Type type) { return null; }
        protected void ReadLayout(string text) { layout = Layout.ForText(text); }
        protected void NotifyWrite(string text) { if (DuringWrite != null) DuringWrite(text); }

        public void RevealAt(int count, bool active)
        {
            Index = count;
            Revealing = active;
            UpdateClipRects();
            SetMaterialProperties(curLineClipRect, curCharClipRect, curCharFadeWidth, curCharSlantAngle);
        }

        private void UpdateClipRects()
        {
            if (Index > Last) return;
            int rowStart = Index >= layout.FirstRow ? layout.FirstRow : 0;
            int y = rowStart > 0 ? 10 : 20;
            int x = Index < 0 ? 0 : (Index - rowStart + 1) * layout.Width;
            curLineClipRect = new Vector4(-5, -10, 10000, Index < 0 ? 30 : y);
            curCharClipRect = new Vector4(x, -10, 10000, Index < 0 ? 30 : y + 10);
            curCharFadeWidth = Index >= 0 && Index < Last ? 2 : 0;
            curCharSlantAngle = 10;
        }

        private void SetMaterialProperties(Vector4 line, Vector4 character, float fade, float slant)
        {
            MaterialUpdates++;
            MaterialLine = line;
            MaterialChar = character;
        }

        public Vector2 GetLastRevealedCharPosition()
        {
            UpdateClipRects();
            return new Vector2(curCharClipRect.x, curLineClipRect.w);
        }
    }
}

namespace UnityEngine.UI
{
    public enum CanvasUpdate { Prelayout, Layout, PostLayout, PreRender, LatePreRender }

    public sealed class TextGenerator
    {
        public string m_LastString;
        public bool m_HasGenerated;
    }

    public abstract class Text : Fixtures.PrinterText
    {
        protected string m_Text = "";
        public TextGenerator cachedTextGenerator { get; private set; }

        protected Text() { cachedTextGenerator = new TextGenerator(); }

        public string text
        {
            get { return m_Text; }
            [MethodImpl(MethodImplOptions.NoInlining)]
            set
            {
#if DISPATCH
                HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, value, delegate {
#endif
                    m_Text = value;
                    NotifyWrite(value);
#if DISPATCH
                });
#endif
            }
        }

        public override string Rendered { get { return text; } set { text = value; } }
    }
}

namespace TMPro
{
    public abstract class TMP_Text : Fixtures.PrinterText
    {
        protected string m_text = "";
        protected bool m_havePropertiesChanged;
        protected bool m_isLayoutDirty;

        public string text
        {
            get { return m_text; }
            [MethodImpl(MethodImplOptions.NoInlining)]
            set
            {
#if DISPATCH
                HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, value, delegate {
#endif
                    m_text = value;
                    m_havePropertiesChanged = m_isLayoutDirty = true;
                    NotifyWrite(value);
#if DISPATCH
                });
#endif
            }
        }

        public override string Rendered { get { return text; } set { text = value; } }

        [MethodImpl(MethodImplOptions.NoInlining)]
        protected void OnPreRenderCanvas()
        {
#if DISPATCH
            HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, null, delegate {
#endif
                if (Available)
                {
                    ReadLayout(text);
                    m_havePropertiesChanged = m_isLayoutDirty = false;
                }
#if DISPATCH
            });
#endif
        }

        public void ForceMeshUpdate(bool ignoreActiveState, bool forceTextReparsing) { OnPreRenderCanvas(); }
        public override void Render() { OnPreRenderCanvas(); }
    }
}

namespace Naninovel.UI
{
    public interface IRevealableText
    {
        Vector2 GetLastRevealedCharPosition();
    }

    public sealed class RevealableUIText : UnityEngine.UI.Text
    {
        public int LastRevealedVisibleCharIndex { get; private set; }
        public int LastVisibleCharIndex { get { return Last; } }
        public float lastCharClipRectX;
        public float lastCharFadeWidth;
        public override int Index { get { return LastRevealedVisibleCharIndex; } protected set { LastRevealedVisibleCharIndex = value; } }

        public override string Text
        {
            get { return text; }
            [MethodImpl(MethodImplOptions.NoInlining)]
            set
            {
#if DISPATCH
                HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, value, delegate {
#endif
                    text = value;
                    RevealAt(-1, false);
#if DISPATCH
                });
#endif
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        public void Rebuild(UnityEngine.UI.CanvasUpdate stage)
        {
#if DISPATCH
            HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, stage, delegate {
#endif
                if (Available && stage == UnityEngine.UI.CanvasUpdate.PreRender)
                {
                    ReadLayout(text);
                    cachedTextGenerator.m_LastString = text;
                    cachedTextGenerator.m_HasGenerated = true;
                }
#if DISPATCH
            });
#endif
        }

        public override void Render() { Rebuild(UnityEngine.UI.CanvasUpdate.PreRender); }
    }

    public sealed class RevealableTMProText : TMPro.TMP_Text
    {
        public int LastRevealedCharIndex { get; private set; }
        public int LastCharIndex { get { return Last; } }
        public float lastCharClipPos;
        public float lastCharFadeWidth;
        public override int Index { get { return LastRevealedCharIndex; } protected set { LastRevealedCharIndex = value; } }

        public override string Text { get { return text; } set { SetTextToReveal(value); } }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private void SetTextToReveal(string value)
        {
#if DISPATCH
            HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, value, delegate {
#endif
                text = value;
                ForceMeshUpdate(false, false);
                RevealAt(-1, false);
#if DISPATCH
            });
#endif
        }
    }

    public interface IInputIndicator
    {
        bool Visible { get; }
        RectTransform RectTransform { get; }
    }

    public sealed class InputIndicator : IInputIndicator
    {
        public bool Visible { get; set; }
        public RectTransform RectTransform { get; private set; }
        public InputIndicator() { RectTransform = new RectTransform(); }
    }

    public sealed class RevealableTextPrinterPanel
    {
        public IRevealableText RevealableText { get; private set; }
        public IInputIndicator InputIndicator { get; private set; }
        public bool PositionIndicatorOverText { get; set; }

        public RevealableTextPrinterPanel(IRevealableText text)
        {
            RevealableText = text;
            InputIndicator = new InputIndicator();
            PositionIndicatorOverText = true;
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        public void Awake()
        {
#if DISPATCH
            HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, null, delegate { });
#endif
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        public void SetWaitForInputIndicatorVisible(bool value)
        {
#if DISPATCH
            HarmonyLib.Harmony.Dispatch(MethodBase.GetCurrentMethod(), this, value, delegate {
#endif
                ((InputIndicator)InputIndicator).Visible = value;
                if (value && PositionIndicatorOverText)
                    InputIndicator.RectTransform.position = RevealableText.GetLastRevealedCharPosition();
#if DISPATCH
            });
#endif
        }
    }
}
