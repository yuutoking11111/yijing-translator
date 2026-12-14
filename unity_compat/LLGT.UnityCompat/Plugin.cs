// SPDX-License-Identifier: MIT
using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using BepInEx;

[assembly: AssemblyVersion("1.0.0.0")]

namespace LLGT.UnityCompat
{
    [BepInPlugin(Id, "LLGT Naninovel Reveal Compatibility", "1.0.0")]
    public sealed class Plugin : BaseUnityPlugin
    {
        internal const string Id = "com.llgt.unitycompat";
        private const string UguiName = "Naninovel.UI.RevealableUIText";
        private const string TmpName = "Naninovel.UI.RevealableTMProText";
        private const string PanelName = "Naninovel.UI.RevealableTextPrinterPanel";
        private static Plugin instance;
        private volatile TextAdapter[] adapters = new TextAdapter[0];
        private readonly Dictionary<int, List<TextState>> components = new Dictionary<int, List<TextState>>();
        private readonly List<Type> attempted = new List<Type>();
        private readonly List<string> warnings = new List<string>();
        private readonly object installLock = new object();
        private int registrations;
        private bool installing;
        private HarmonyBinding harmony;
        private PanelBinding panel;

        private void Awake()
        {
            instance = this;
            AppDomain.CurrentDomain.AssemblyLoad += AssemblyLoaded;
            Install();
            if (adapters.Length == 0)
                Logger.LogInfo("No compatible Naninovel reveal printer and Harmony 2 API are currently available.");
        }

        private void AssemblyLoaded(object sender, AssemblyLoadEventArgs args)
        {
            try
            {
                Assembly assembly = args.LoadedAssembly;
                if (assembly.GetName().Name == "0Harmony" || assembly.GetType(UguiName) != null ||
                    assembly.GetType(TmpName) != null || assembly.GetType(PanelName) != null)
                    Install();
            }
            catch (Exception error) { Warn("assembly discovery", error); }
        }

        private void Install()
        {
            lock (installLock)
            {
                if (installing) return;
                installing = true;
                try
                {
                    Type ugui = Reflection.FindType(UguiName);
                    Type tmp = Reflection.FindType(TmpName);
                    if (ugui == null && tmp == null) return;
                    if (harmony == null)
                    {
                        Type harmonyType = Reflection.FindType("HarmonyLib.Harmony", "0Harmony");
                        if (harmonyType == null) return;
                        harmony = new HarmonyBinding(harmonyType);
                    }

                    InstallAdapter(ugui, false);
                    InstallAdapter(tmp, true);
                    Type panelType = Reflection.FindType(PanelName);
                    if (adapters.Length > 0 && panelType != null && !attempted.Contains(panelType))
                    {
                        attempted.Add(panelType);
                        try { panel = new PanelBinding(panelType, harmony); }
                        catch (Exception error) { Warn(PanelName, error); }
                    }
                    if (ugui != null && tmp != null && panelType != null)
                        AppDomain.CurrentDomain.AssemblyLoad -= AssemblyLoaded;
                }
                catch (Exception error) { Warn("patch setup", error); }
                finally { installing = false; }
            }
        }

        private void InstallAdapter(Type type, bool tmp)
        {
            if (type == null || attempted.Contains(type)) return;
            attempted.Add(type);
            try
            {
                var adapter = new TextAdapter(type, tmp);
                harmony.Add(
                    new Hooks(adapter.OwnerSetter, "BeginAssignment", null, "EndAssignment"),
                    new Hooks(adapter.RenderedSetter, "BeginWrite", null, "EndWrite"),
                    new Hooks(adapter.GeometryCommit, null, tmp ? "AfterTmpLayout" : "AfterUguiLayout", null));
                var registered = new TextAdapter[adapters.Length + 1];
                Array.Copy(adapters, registered, adapters.Length);
                registered[registered.Length - 1] = adapter;
                adapters = registered;
                Logger.LogInfo("Naninovel reveal reconciliation enabled for " + type.FullName);
            }
            catch (Exception error) { Warn(type.FullName, error); }
        }

        private void OnDestroy()
        {
            AppDomain.CurrentDomain.AssemblyLoad -= AssemblyLoaded;
            try { if (harmony != null) harmony.RemoveAll(); }
            catch (Exception error) { Warn("patch removal", error); }
            finally { if (instance == this) instance = null; }
        }

        internal void Warn(string operation, Exception error)
        {
            try
            {
                lock (warnings)
                    if (!warnings.Contains(operation))
                    {
                        warnings.Add(operation);
                        Logger.LogWarning("Naninovel reveal reconciliation (" + operation + "): " +
                            (error.InnerException ?? error).Message);
                    }
            }
            catch (Exception) { }
        }

        private TextState GetState(object target, bool create)
        {
            int hash = RuntimeHelpers.GetHashCode(target);
            List<TextState> bucket;
            if (components.TryGetValue(hash, out bucket))
                foreach (TextState state in bucket)
                    if (ReferenceEquals(state.Target.Target, target)) return state;
            if (!create) return null;

            foreach (TextAdapter adapter in adapters)
            {
                if (!adapter.Type.IsInstanceOfType(target)) continue;
                if (++registrations % 128 == 0) RemoveCollectedComponents();
                if (!components.TryGetValue(hash, out bucket))
                    components.Add(hash, bucket = new List<TextState>(1));
                var state = new TextState(target, adapter);
                bucket.Add(state);
                return state;
            }
            return null;
        }

        private void RemoveCollectedComponents()
        {
            var empty = new List<int>();
            foreach (KeyValuePair<int, List<TextState>> entry in components)
            {
                entry.Value.RemoveAll(delegate(TextState state) { return !state.Target.IsAlive; });
                if (entry.Value.Count == 0) empty.Add(entry.Key);
            }
            foreach (int hash in empty) components.Remove(hash);
        }

        private static void BeginAssignment(object __instance, out TextState __state)
        {
            __state = null;
            if (instance == null) return;
            try
            {
                __state = instance.GetState(__instance, true);
                if (__state != null && __state.AssignmentDepth++ == 0)
                {
                    ++__state.Revision;
                    __state.Pending = null;
                }
            }
            catch (Exception error) { instance.Warn("assignment", error); }
        }

        private static void EndAssignment(TextState __state)
        {
            if (__state != null) --__state.AssignmentDepth;
        }

        private static void BeginWrite(object __instance, string __0, out TextState __state)
        {
            __state = null;
            if (instance == null) return;
            try
            {
                TextState state = instance.GetState(__instance, true);
                if (state == null || state.AssignmentDepth != 0 || state.Write != null || state.Applying) return;
                string oldText = state.Adapter.ReadText(__instance);
                if (String.Equals(oldText, __0, StringComparison.Ordinal)) return;
                RevealSnapshot snapshot = state.Pending == null
                    ? state.Adapter.Capture(__instance) : state.Pending.Snapshot;
                state.Write = new TextWrite(state.Revision, oldText, snapshot);
                __state = state;
            }
            catch (Exception error) { instance.Warn("text write capture", error); }
        }

        private static void EndWrite(object __instance, TextState __state, Exception __exception)
        {
            if (instance == null || __state == null) return;
            TextWrite write = __state.Write;
            __state.Write = null;
            if (__exception != null || write == null || write.Revision != __state.Revision) return;
            try
            {
                string text = __state.Adapter.ReadText(__instance);
                if (String.Equals(text, write.Text, StringComparison.Ordinal)) return;
                __state.Pending = new TextWrite(++__state.Revision, text, write.Snapshot);
                if (__state.Adapter.ForceMesh != null)
                    __state.Adapter.ForceMesh.Invoke(__instance, __state.Adapter.ForceMeshArguments);
            }
            catch (Exception error) { instance.Warn("text write completion", error); }
        }

        private static void AfterUguiLayout(object __instance, int __0)
        {
            // CanvasUpdate.PreRender is the pass in which Graphic.Rebuild updates vertices.
            if (__0 == 3) AfterTmpLayout(__instance);
        }

        private static void AfterTmpLayout(object __instance)
        {
            if (instance == null) return;
            try { instance.AfterLayout(__instance); }
            catch (Exception error) { instance.Warn("layout callback", error); }
        }

        private void AfterLayout(object target)
        {
            TextState state = GetState(target, false);
            if (state == null || state.Pending == null || state.Applying || state.Write != null ||
                state.AssignmentDepth != 0) return;
            state.Applying = true;
            try
            {
                TextWrite pending = state.Pending;
                if (pending.Revision != state.Revision ||
                    !String.Equals(state.Adapter.ReadText(target), pending.Text, StringComparison.Ordinal))
                    state.Pending = null;
                else if (state.Adapter.LayoutIsCurrent(target, pending.Text))
                {
                    state.Pending = null;
                    int index = state.Adapter.Reconcile(target, pending.Snapshot);
                    if (index >= 0 && panel != null && state.Revision == pending.Revision)
                        panel.Reposition(state, target);
                }
            }
            catch (Exception error)
            {
                state.Pending = null;
                Warn("layout reconciliation", error);
            }
            finally { state.Applying = false; }
        }

        private static void RegisterPanel(object __instance)
        {
            if (instance == null || instance.panel == null) return;
            try
            {
                object text = instance.panel.GetText(__instance);
                if (text == null) return;
                TextState state = instance.GetState(text, true);
                if (state != null) state.Panel = new WeakReference(__instance);
            }
            catch (Exception error) { instance.Warn("indicator registration", error); }
        }
    }

    internal sealed class TextState
    {
        internal readonly WeakReference Target;
        internal readonly TextAdapter Adapter;
        internal WeakReference Panel;
        internal int Revision;
        internal int AssignmentDepth;
        internal bool Applying;
        internal TextWrite Write;
        internal TextWrite Pending;

        internal TextState(object target, TextAdapter adapter)
        {
            Target = new WeakReference(target);
            Adapter = adapter;
        }
    }

    internal sealed class TextWrite
    {
        internal readonly int Revision;
        internal readonly string Text;
        internal readonly RevealSnapshot Snapshot;

        internal TextWrite(int revision, string text, RevealSnapshot snapshot)
        {
            Revision = revision;
            Text = text;
            Snapshot = snapshot;
        }
    }
}
