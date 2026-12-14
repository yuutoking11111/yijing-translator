// SPDX-License-Identifier: MIT
// Compile-time declarations. Only LLGT.UnityCompat.dll is distributed.
using System;
using System.Reflection;

[assembly: AssemblyVersion("5.4.0.0")]

namespace BepInEx
{
    [AttributeUsage(AttributeTargets.Class)]
    public sealed class BepInPlugin : Attribute
    {
        public BepInPlugin(string guid, string name, string version) { }
    }

    public abstract class BaseUnityPlugin
    {
        protected Logging.ManualLogSource Logger { get { return new Logging.ManualLogSource(); } }
    }
}

namespace BepInEx.Logging
{
    public class ManualLogSource
    {
        public void LogInfo(object data) { Console.WriteLine(data); }
        public void LogWarning(object data) { Console.WriteLine(data); }
    }
}
