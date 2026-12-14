// SPDX-License-Identifier: MIT
using System;
using System.Reflection;
using System.Runtime.CompilerServices;
using Fixtures;
using LLGT.UnityCompat;
using Naninovel.UI;
using UnityEngine;

internal static class Program
{
    private static int checks;

    private static void Main(string[] args)
    {
        Assembly.LoadFrom("0Harmony.dll");
        var plugin = new Plugin();
        Invoke(plugin, "Awake");
        try
        {
            if (args.Length > 0 && args[0] != "empty")
            {
                Assembly.LoadFrom(args[0]);
                RunMatrix();
                Console.WriteLine("{0} reveal cases passed in a {1}-bit CLR.", checks, IntPtr.Size * 8);
            }
            else Console.WriteLine("Empty startup completed without Unity assemblies.");
        }
        finally { Invoke(plugin, "OnDestroy"); }
    }

    private static void Invoke(Plugin plugin, string method)
    {
        typeof(Plugin).GetMethod(method, BindingFlags.Instance | BindingFlags.NonPublic).Invoke(plugin, null);
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static void RunMatrix()
    {
        Run(delegate { return new RevealableUIText(); });
        Run(delegate { return new RevealableTMProText(); });
    }

    private static void Run(Func<PrinterText> create)
    {
        const string old = "old shape";
        const string replacement = "new phrase";
        Layout.Register(old, old.Length, 5);
        Layout.Register(replacement, replacement.Length, 2);

        PrinterText inline = create();
        inline.DuringWrite = delegate(string value)
        {
            if (value == old) inline.Rendered = replacement;
        };
        inline.Text = old;
        inline.Render();
        Verify(inline, "inline stays hidden", -1, 0, 30);
        inline.RevealAt(replacement.Length - 1, false);
        Verify(inline, "inline uses translated geometry", replacement.Length - 1, 20, 20);

        PrinterText hidden = Prepare(create, old, -1, false);
        hidden.Rendered = replacement;
        hidden.Render();
        Verify(hidden, "delayed while hidden", -1, 0, 30);

        const string partial = "abcdefghijklmnopqrst";
        Layout.Register(partial, partial.Length, 3);
        PrinterText moving = Prepare(create, partial, 11, true);
        moving.Rendered = replacement;
        moving.Render();
        Verify(moving, "active reveal rebased from beyond the new end", 5, 12, 20);
        Assert(moving.Revealing, "active reveal stays active");

        Complete(create, old, replacement, "1 to 1 longer", 20, 20);
        const string english = "You must be aware of our strict routine and we certainly do not tolerate any late soldiers";
        const string chinese = "\u4f60\u4eec\u4e00\u5b9a\u5df2\u7ecf\u4e86\u89e3\u6211\u4eec\u7684\u4e25\u683c\u4f5c\u606f\uff0c\u6211\u4eec\u7edd\u4e0d\u5141\u8bb8\u6709\u4efb\u4f55\u8fdf\u5230\u7684\u58eb\u5175\u3002";
        Assert(english.Length == 90 && chinese.Length == 31, "regression input sizes");
        Layout.Register(english, 73, 4);
        Layout.Register(chinese, chinese.Length, 6);
        Complete(create, english, chinese, "2 to 1", 186, 20);
        Complete(create, chinese, english, "1 to 2", 68, 10);
        const string doubleRow = "two new rows";
        Layout.Register(doubleRow, 7, 9);
        Complete(create, english, doubleRow, "2 to 2 shorter", 45, 10);
        const string same = "new width";
        Assert(old.Length == same.Length, "same index fixture");
        Layout.Register(same, same.Length, 9);
        Complete(create, old, same, "equal end with different glyph widths", 81, 20);

        PrinterText inactive = Prepare(create, english, english.Length - 1, false);
        inactive.Available = false;
        inactive.Rendered = chinese;
        inactive.Render();
        Assert(inactive.Index == english.Length - 1, "stale or unavailable geometry was used");
        inactive.Available = true;
        inactive.Render();
        Verify(inactive, "layout deferred while inactive", chinese.Length - 1, 186, 20);

        PrinterText superseded = Prepare(create, english, english.Length - 1, false);
        superseded.Available = false;
        superseded.Rendered = chinese;
        superseded.Text = same;
        superseded.Available = true;
        superseded.Render();
        Verify(superseded, "new native assignment invalidates queued translation", -1, 0, 30);
        superseded.RevealAt(same.Length - 1, false);
        Verify(superseded, "new native assignment reveals normally", same.Length - 1, 81, 20);

        PrinterText queued = Prepare(create, english, english.Length - 1, false);
        queued.Available = false;
        queued.Rendered = chinese;
        queued.Rendered = doubleRow;
        queued.Available = true;
        queued.Render();
        Verify(queued, "consecutive writes use newest geometry", doubleRow.Length - 1, 45, 10);

        PrinterText recovered = Prepare(create, english, english.Length - 1, false);
        recovered.DuringWrite = delegate { throw new InvalidOperationException("fixture assignment failure"); };
        bool originalThrew = false;
        try { recovered.Text = "failure"; }
        catch (InvalidOperationException error) { originalThrew = error.Message == "fixture assignment failure"; }
        Assert(originalThrew, "original error is preserved");
        recovered.DuringWrite = null;
        recovered.Rendered = chinese;
        recovered.Render();
        Verify(recovered, "assignment finalizer releases owner state", chinese.Length - 1, 186, 20);

        PrinterText empty = Prepare(create, old, old.Length - 1, false);
        empty.Rendered = "";
        empty.Render();
        Verify(empty, "empty replacement", -1, 0, 30);
        Complete(create, old, "a", "single character replacement", 1, 20);
    }

    private static PrinterText Prepare(Func<PrinterText> create, string text, int index, bool active)
    {
        PrinterText component = create();
        component.Text = text;
        component.Render();
        component.RevealAt(index, active);
        return component;
    }

    private static void Complete(Func<PrinterText> create, string before, string after, string label, int x, int y)
    {
        PrinterText component = Prepare(create, before, before.Length - 1, false);
        var panel = new RevealableTextPrinterPanel(component);
        panel.Awake();
        panel.SetWaitForInputIndicatorVisible(true);
        int materialWrites = component.MaterialUpdates;
        component.Rendered = after;
        if (component is RevealableUIText)
        {
            ((RevealableUIText)component).Rebuild(UnityEngine.UI.CanvasUpdate.Layout);
            Assert(component.MaterialUpdates == materialWrites, "UGUI committed before PreRender");
        }
        component.Render();
        Verify(component, label, after.Length - 1, x, y);
        Vector3 indicator = panel.InputIndicator.RectTransform.position;
        Assert(indicator.x == x && indicator.y == y, label + " indicator");
        Assert(component.MaterialUpdates == materialWrites + 1, label + " material applied once");
    }

    private static void Verify(PrinterText component, string label, int index, int x, int y)
    {
        string description = component.GetType().Name + " " + label;
        Assert(component.Index == index, description + " reveal index " + component.Index + " expected " + index);
        Assert(component.MaterialChar.x == x && component.MaterialChar.y == -10 &&
            component.MaterialChar.z == 10000 && component.MaterialChar.w == (index < 0 ? 30 : y + 10),
            description + " character rect");
        Assert(component.MaterialLine.x == -5 && component.MaterialLine.y == -10 &&
            component.MaterialLine.z == 10000 && component.MaterialLine.w == y, description + " line rect");
        checks++;
    }

    private static void Assert(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }
}
