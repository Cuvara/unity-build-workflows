using System;
using System.Collections.Generic;
using System.IO;
using UnityEditor;
using UnityEngine;

namespace Company.BuildPipeline.Editor
{
    /// <summary>
    /// Makes the workflow's <c>build-env</c> variables visible to a batch-mode build
    /// that the workflow could not hand them to directly.
    ///
    /// The game-ci lanes run Unity in a container that game-ci starts itself, and
    /// game-ci forwards only a fixed list of variable names. The toolkit therefore
    /// writes the caller's KEY=VALUE lines to a file in the workspace, which is
    /// mounted into the container, and this class reads it when the editor loads.
    /// Other lanes already have the variables in the process environment; for them
    /// this class changes nothing, because a variable that is already set is never
    /// overwritten.
    ///
    /// The file is TOOLKIT_BUILD_ENV_FILE when that path exists, otherwise
    /// ${GITHUB_WORKSPACE}/.toolkit-build-env (the host path is not visible
    /// inside a container).
    ///
    /// Batch mode only: an interactive editor never reads the file. Values are
    /// never logged, only names. Never throws: a build must not fail because
    /// this convenience could not read a file.
    /// </summary>
    [InitializeOnLoad]
    public static class BuildEnvironmentLoader
    {
        const string FilePointerVariable = "TOOLKIT_BUILD_ENV_FILE";
        const string WorkspaceVariable = "GITHUB_WORKSPACE";
        const string DefaultFileName = ".toolkit-build-env";
        const string LogPrefix = "[BuildEnv]";

        static BuildEnvironmentLoader()
        {
            if (!Application.isBatchMode)
                return;

            try
            {
                Load();
            }
            catch (Exception ex)
            {
                // Message only: an exception can quote the offending line.
                Debug.LogWarning($"{LogPrefix} could not load the build env file: {ex.GetType().Name}");
            }
        }

        static void Load()
        {
            var path = ResolvePath(out var source);
            if (string.IsNullOrEmpty(path))
                return;

            // The source is a variable name or a fixed file name, never file content.
            Debug.Log($"{LogPrefix} reading the build env file from {source}");

            var applied = new List<string>();
            var kept = new List<string>();

            foreach (var raw in File.ReadAllLines(path))
            {
                var line = raw.Trim();
                if (line.Length == 0 || line[0] == '#')
                    continue;

                var eq = line.IndexOf('=');
                if (eq <= 0)
                    continue;

                var name = line.Substring(0, eq);
                var value = line.Substring(eq + 1);

                if (Environment.GetEnvironmentVariable(name) != null)
                {
                    kept.Add(name);
                    continue;
                }

                Environment.SetEnvironmentVariable(name, value);
                applied.Add(name);
            }

            if (applied.Count > 0)
                Debug.Log($"{LogPrefix} loaded {applied.Count} variable(s) from the build env file: {string.Join(", ", applied)}");
            if (kept.Count > 0)
                Debug.Log($"{LogPrefix} kept {kept.Count} variable(s) already set in the environment: {string.Join(", ", kept)}");
        }

        /// <summary>
        /// Picks the env file to read, or returns null when there is none.
        /// TOOLKIT_BUILD_ENV_FILE wins when it points at a file that exists. It is
        /// a path on the runner host, so inside a game-ci container it usually does
        /// not exist; the loader then falls back to the default file in the mounted
        /// workspace instead of loading nothing.
        /// </summary>
        static string ResolvePath(out string source)
        {
            source = null;

            var explicitPath = Environment.GetEnvironmentVariable(FilePointerVariable);
            if (!string.IsNullOrEmpty(explicitPath) && File.Exists(explicitPath))
            {
                source = FilePointerVariable;
                return explicitPath;
            }

            var workspace = Environment.GetEnvironmentVariable(WorkspaceVariable);
            if (string.IsNullOrEmpty(workspace))
                return null;

            var fallback = Path.Combine(workspace, DefaultFileName);
            if (!File.Exists(fallback))
                return null;

            source = string.IsNullOrEmpty(explicitPath)
                ? $"{WorkspaceVariable}/{DefaultFileName}"
                : $"{WorkspaceVariable}/{DefaultFileName} ({FilePointerVariable} does not exist here)";
            return fallback;
        }
    }
}
