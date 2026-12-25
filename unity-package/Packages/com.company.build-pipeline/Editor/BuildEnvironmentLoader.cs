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
            var path = ResolvePath();
            if (string.IsNullOrEmpty(path) || !File.Exists(path))
                return;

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

        static string ResolvePath()
        {
            var explicitPath = Environment.GetEnvironmentVariable(FilePointerVariable);
            if (!string.IsNullOrEmpty(explicitPath))
                return explicitPath;

            var workspace = Environment.GetEnvironmentVariable(WorkspaceVariable);
            return string.IsNullOrEmpty(workspace) ? null : Path.Combine(workspace, DefaultFileName);
        }
    }
}
