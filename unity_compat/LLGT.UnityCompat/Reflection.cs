// SPDX-License-Identifier: MIT
using System;
using System.Collections.Generic;
using System.Reflection;

namespace LLGT.UnityCompat
{
    internal static class Reflection
    {
        private const BindingFlags Members = BindingFlags.Public | BindingFlags.NonPublic |
            BindingFlags.Instance | BindingFlags.Static | BindingFlags.DeclaredOnly;

        internal static Type FindType(string name, string assemblyName = null)
        {
            foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                if (assemblyName != null && assembly.GetName().Name != assemblyName) continue;
                Type type = assembly.GetType(name, false);
                if (type != null) return type;
            }
            return null;
        }

        internal static MethodInfo Method(Type type, string name, params Type[] parameters)
        {
            for (; type != null; type = type.BaseType)
            {
                MethodInfo method = type.GetMethod(name, Members, null, parameters, null);
                if (method != null) return method;
            }
            return null;
        }

        internal static FieldInfo Field(Type type, string name)
        {
            for (; type != null; type = type.BaseType)
            {
                FieldInfo field = type.GetField(name, Members);
                if (field != null) return field;
            }
            return null;
        }

        internal static PropertyInfo Property(Type type, string name)
        {
            for (; type != null; type = type.BaseType)
            {
                PropertyInfo property = type.GetProperty(name, Members);
                if (property != null) return property;
            }
            return null;
        }

        internal static T Require<T>(T member, string name) where T : class
        {
            if (member == null) throw new MissingMemberException(name);
            return member;
        }
    }

    internal sealed class Hooks
    {
        internal readonly MethodInfo Target;
        internal readonly MethodInfo Prefix;
        internal readonly MethodInfo Postfix;
        internal readonly MethodInfo Finalizer;

        internal Hooks(MethodInfo target, string prefix, string postfix, string finalizer)
        {
            Target = Reflection.Require(target, "Patch target");
            const BindingFlags flags = BindingFlags.NonPublic | BindingFlags.Static;
            Prefix = prefix == null ? null : typeof(Plugin).GetMethod(prefix, flags);
            Postfix = postfix == null ? null : typeof(Plugin).GetMethod(postfix, flags);
            Finalizer = finalizer == null ? null : typeof(Plugin).GetMethod(finalizer, flags);
        }
    }

    internal sealed class HarmonyBinding
    {
        private readonly object harmony;
        private readonly ConstructorInfo harmonyMethod;
        private readonly MethodInfo patch;
        private readonly MethodInfo unpatch;
        private readonly int parameterCount;
        private readonly List<Hooks> installed = new List<Hooks>();

        internal HarmonyBinding(Type harmonyType)
        {
            if (harmonyType.Assembly.GetName().Version.Major != 2)
                throw new NotSupportedException("Harmony 2 is required.");
            Type methodType = harmonyType.Assembly.GetType("HarmonyLib.HarmonyMethod", true);
            harmonyMethod = Reflection.Require(methodType.GetConstructor(new[] { typeof(MethodInfo) }), "HarmonyMethod");
            patch = Reflection.Method(harmonyType, "Patch", typeof(MethodBase), methodType, methodType,
                methodType, methodType);
            if (patch == null)
                patch = Reflection.Method(harmonyType, "Patch", typeof(MethodBase), methodType, methodType,
                    methodType, methodType, methodType);
            parameterCount = Reflection.Require(patch, "Harmony.Patch").GetParameters().Length;
            if (patch.GetParameters()[4].Name != "finalizer")
                throw new MissingMemberException("Harmony.Patch finalizer parameter");
            unpatch = Reflection.Require(Reflection.Method(harmonyType, "Unpatch", typeof(MethodBase),
                typeof(MethodInfo)), "Harmony.Unpatch");
            harmony = Activator.CreateInstance(harmonyType, Plugin.Id);
        }

        internal void Add(params Hooks[] targets)
        {
            int start = installed.Count;
            try
            {
                foreach (Hooks hooks in targets)
                {
                    var arguments = new object[parameterCount];
                    arguments[0] = hooks.Target;
                    arguments[1] = Wrap(hooks.Prefix);
                    arguments[2] = Wrap(hooks.Postfix);
                    arguments[4] = Wrap(hooks.Finalizer);
                    installed.Add(hooks);
                    patch.Invoke(harmony, arguments);
                }
            }
            catch
            {
                RemoveFrom(start);
                throw;
            }
        }

        internal void RemoveAll() { RemoveFrom(0); }

        private object Wrap(MethodInfo method)
        {
            return method == null ? null : harmonyMethod.Invoke(new object[] { method });
        }

        private void RemoveFrom(int start)
        {
            Exception firstError = null;
            for (int i = installed.Count - 1; i >= start; --i)
            {
                Hooks hooks = installed[i];
                foreach (MethodInfo method in new[] { hooks.Prefix, hooks.Postfix, hooks.Finalizer })
                {
                    if (method == null) continue;
                    try { unpatch.Invoke(harmony, new object[] { hooks.Target, method }); }
                    catch (Exception error) { if (firstError == null) firstError = error; }
                }
            }
            installed.RemoveRange(start, installed.Count - start);
            if (firstError != null) throw firstError;
        }
    }
}
