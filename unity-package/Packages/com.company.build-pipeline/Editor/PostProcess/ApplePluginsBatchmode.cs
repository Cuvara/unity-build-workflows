// ApplePluginsBatchmode -- lets Apple's Unity plug-ins (com.apple.unityplugin.*)
// link their native libraries into a batchmode player build.
//
// Apple.Core.ApplePlugInEnvironment keeps the plug-ins' native libraries
// (AppleCoreNative.framework, GameKitWrapper.framework, ...) in a static table.
// In the Editor it fills the table from EditorApplication.update; in batchmode
// only from OnPostprocessAllAssets(..., didDomainReload: true), which Unity calls
// only when the session imports something. A CI player build on a warm Library
// imports nothing, so the table stays empty, the plug-ins' post-process logs
// "Cannot locate a Release or Debug Apple.Core native library for iOS", embeds
// no framework, and Xcode fails to link UnityFramework (undefined _AppleCore_*,
// _NSNumber_*, _GK* symbols; xcodebuild archive exit 65).
//
// EnsureInitialized() runs that same batchmode initialization before
// BuildPlayer when the table is empty. Reflection only: a project without the
// plug-ins is untouched, and nothing here depends on their assembly.

using System;
using System.Collections;
using System.Reflection;
using UnityEditor;
using UnityEngine;

namespace Company.BuildPipeline.Editor
{
    public static class ApplePluginsBatchmode
    {
        private const string Tag = "[PlayerBuilder]";
        private const string EnvironmentType = "Apple.Core.ApplePlugInEnvironment, Apple.Core.Editor";
        private const string PackagesField = "_appleUnityPackages";
        private const string InitMethod = "OnPostprocessAllAssets";

        /// <summary>True for the targets Apple's plug-ins process (their post-process only runs for these).</summary>
        public static bool IsAppleTarget(BuildTarget target)
        {
            switch (target)
            {
                case BuildTarget.iOS:
                case BuildTarget.tvOS:
                case BuildTarget.StandaloneOSX:
                    return true;
                default:
                    return target.ToString() == "VisionOS";
            }
        }

        /// <summary>
        /// Fills Apple.Core's table of native libraries when this batchmode session has not, so the
        /// plug-ins' post-process can embed and link them. Never throws: a failure is logged and the
        /// build goes on as it would have.
        /// </summary>
        public static void EnsureInitialized(BuildTarget target)
        {
            if (!IsAppleTarget(target))
            {
                return;
            }
            try
            {
                Type environment = Type.GetType(EnvironmentType);
                if (environment == null)
                {
                    return; // no Apple Unity plug-ins in this project
                }
                const BindingFlags flags = BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public;
                FieldInfo packagesField = environment.GetField(PackagesField, flags);
                int before = Count(packagesField);
                if (before > 0)
                {
                    Debug.Log($"{Tag} Apple plug-ins: {before} package(s) already tracked.");
                    return;
                }
                MethodInfo init = environment.GetMethod(InitMethod, flags);
                if (init == null)
                {
                    Debug.LogWarning($"{Tag} Apple plug-ins: {environment.FullName}.{InitMethod} not found; "
                                     + "their native libraries may not be linked.");
                    return;
                }
                var empty = new string[0];
                ParameterInfo[] parameters = init.GetParameters();
                object[] args = parameters.Length == 5
                    ? new object[] { empty, empty, empty, empty, true }
                    : new object[] { empty, empty, empty, empty };
                init.Invoke(null, args);
                int after = Count(packagesField);
                if (after > 0)
                {
                    Debug.Log($"{Tag} Apple plug-ins: initialized for batchmode, {after} package(s) tracked.");
                }
                else
                {
                    Debug.LogWarning($"{Tag} Apple plug-ins: still no package tracked after initialization; "
                                     + "their native libraries may not be linked.");
                }
            }
            catch (Exception exception)
            {
                Exception inner = exception is TargetInvocationException && exception.InnerException != null
                    ? exception.InnerException
                    : exception;
                Debug.LogWarning($"{Tag} Apple plug-ins: initialization failed ({inner.GetType().Name}: {inner.Message}); "
                                 + "their native libraries may not be linked.");
            }
        }

        private static int Count(FieldInfo field)
        {
            return field?.GetValue(null) is ICollection collection ? collection.Count : 0;
        }
    }
}
