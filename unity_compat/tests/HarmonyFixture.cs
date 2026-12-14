// SPDX-License-Identifier: MIT
// A dispatch fixture for running the compiled hooks without native detours.
using System;
using System.Collections.Generic;
using System.Reflection;

#if HARMONY1
[assembly: AssemblyVersion("1.2.0.0")]
#else
[assembly: AssemblyVersion("2.9.0.0")]
#endif

namespace HarmonyLib
{
    public class HarmonyMethod
    {
        internal readonly MethodInfo Method;
        public HarmonyMethod(MethodInfo method) { Method = method; }
    }

    public class Harmony
    {
        private static readonly Dictionary<MethodBase, HarmonyMethod[]> Patches =
            new Dictionary<MethodBase, HarmonyMethod[]>();

        public Harmony(string id) { }

        public MethodInfo Patch(MethodBase original, HarmonyMethod prefix, HarmonyMethod postfix,
            HarmonyMethod transpiler, HarmonyMethod finalizer)
        {
            Patches.Add(original, new[] { prefix, postfix, finalizer });
            return null;
        }

        public void Unpatch(MethodBase original, MethodInfo patch)
        {
            HarmonyMethod[] hooks;
            if (!Patches.TryGetValue(original, out hooks)) return;
            for (int i = 0; i < hooks.Length; ++i)
                if (hooks[i] != null && hooks[i].Method == patch) hooks[i] = null;
            if (hooks[0] == null && hooks[1] == null && hooks[2] == null) Patches.Remove(original);
        }

        public static void Dispatch(MethodBase method, object instance, object argument, Action original)
        {
            HarmonyMethod[] hooks;
            if (!Patches.TryGetValue(method, out hooks))
            {
                original();
                return;
            }

            object state = Invoke(hooks[0], instance, argument, null, null);
            Exception failure = null;
            try
            {
                original();
                Invoke(hooks[1], instance, argument, state, null);
            }
            catch (Exception error) { failure = error; throw; }
            finally { Invoke(hooks[2], instance, argument, state, failure); }
        }

        private static object Invoke(HarmonyMethod hook, object component, object argument, object state,
            Exception failure)
        {
            if (hook == null) return state;
            ParameterInfo[] parameters = hook.Method.GetParameters();
            var values = new object[parameters.Length];
            int stateIndex = -1;
            for (int i = 0; i < values.Length; ++i)
            {
                switch (parameters[i].Name)
                {
                    case "__instance": values[i] = component; break;
                    case "__state": values[i] = state; stateIndex = i; break;
                    case "__exception": values[i] = failure; break;
                    case "__0": values[i] = Convert.ChangeType(argument, parameters[i].ParameterType); break;
                    default: throw new InvalidOperationException(parameters[i].Name);
                }
            }
            hook.Method.Invoke(null, values);
            return stateIndex < 0 ? state : values[stateIndex];
        }
    }
}
