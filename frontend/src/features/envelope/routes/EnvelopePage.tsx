// @size-exception: planning/archive/dated/2026-06-07/assembly-builder-hardening/phases/phase-04-frontend-refactors.md
// EnvelopePage owns route guarding, active assembly selection, dialog dispatch,
// and zoom for the envelope workspace. Paint-mode and dialog state live in
// `usePaintMode` / `useEnvelopeDialogs`; server state lives in the envelope
// hooks; canvas/sidebar/specification layout details stay in feature
// components so browser and MCP mutations share the semantic command boundary.
import "../envelope.css";
import "../condensation.css";
import { Download, FileSpreadsheet, FileText, Upload } from "lucide-react";
import { Navigate, NavLink, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useCallback, useMemo, useRef, useState } from "react";
import { errorMessage } from "../../../shared/lib/errors";
import { AppSubTabLink, AppSubTabs } from "../../../shared/ui/AppSubTabs";
import { AppMenu, AppMenuItem } from "../../../shared/ui/AppMenu";
import { useMaterialsQuery } from "../../catalogs/hooks";
import type { DocumentationAudiencePolicy } from "../../documentation/lib";
import type { ProjectDetail } from "../../projects/types";
import {
  useAssemblyCondensationQuery,
  useAssemblyThermalQuery,
  useEnvelopeAttachmentMutation,
  useEnvelopeCommandMutation,
  useEnvelopeHbjsonExportMutation,
  useEnvelopeReadQuery,
  useMaterialCatalogDriftQuery,
} from "../hooks";
import { envelopeReadSource, naturalSortAssemblies } from "../lib";
import {
  envelopeAssembliesPath,
  envelopeAssemblyPath,
  activeAssemblyIdFromSubpath,
  envelopeSubpath,
  envelopeMaterialsPath,
  isEnvelopeSubroute,
} from "../paths";
import { AssemblyWorkspace } from "../components/AssemblyWorkspace";
import { ThermalStandardSelect } from "../components/ThermalStandardSelect";
import { EnvelopeEditorDialogs } from "../components/EnvelopeEditorDialogs";
import { PhppExportWarningDialog } from "../components/PhppExportWarningDialog";
import { ImportConstructionsDialog } from "../components/dialogs/ImportConstructionsDialog";
import { useEnvelopeCommandJournal } from "../hooks/useEnvelopeCommandJournal";
import { usePaintMode } from "../hooks/usePaintMode";
import { useEnvelopeDialogs } from "../hooks/useEnvelopeDialogs";
import { useEnvelopeCanvasZoom } from "../hooks/useEnvelopeCanvasZoom";
import { useEnvelopeHbjsonImport } from "../hooks/useEnvelopeHbjsonImport";
import { useEnvelopePhppExport } from "../hooks/useEnvelopePhppExport";
import { useAssemblyPdfExport } from "../hooks/useAssemblyPdfExport";
import {
  EnvelopeEmptyState,
  EnvelopeErrorState,
  EnvelopeLoadingState,
} from "../components/EnvelopeStates";
import { MaterialDriftDialog } from "../components/MaterialDrift";
import { MaterialsPanel } from "../components/MaterialsPanel";
import { CondensationRiskModal } from "../components/CondensationRiskModal";
import { ProjectMaterialEditorModal } from "../components/ProjectMaterialEditorModal";
import type { ProjectMaterialEditorInitialFocus } from "../components/ProjectMaterialEditor";
import { nextZoomStep, previousZoomStep } from "../canvas-constants";
import type {
  ConstructionResolution,
  EnvelopeAttachmentChange,
  EnvelopeCommand,
  EnvelopeReadResponse,
  MaterialResolution,
} from "../types";
import {
  confirmDraftExport,
  countAssemblyMaterialDrift,
  countProjectMaterialDrift,
  exportErrorDetails,
  hasCatalogOriginMaterials,
} from "./page-helpers";
import { materialHasCatalogAction, materialReviewBannerLabel } from "../drift";

export function EnvelopePage({
  project,
  audiencePolicy,
}: {
  project: ProjectDetail;
  audiencePolicy: DocumentationAudiencePolicy;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [condensationOpen, setCondensationOpen] = useState(false);
  const [condensationMaterialTarget, setCondensationMaterialTarget] = useState<{
    id: string;
    focus: ProjectMaterialEditorInitialFocus;
  } | null>(null);
  const isViewer = project.access_mode === "viewer";
  const isLocked = project.active_version?.locked ?? false;
  const canEdit = !isViewer && !isLocked;
  // Temporary public-moisture boundary: keep this named guard paired with the
  // query and AssemblyHeader until condensation is supported for public use.
  const showMoisture = audiencePolicy === "authenticated";
  const source = envelopeReadSource(project);
  const query = useEnvelopeReadQuery(project.id, project.active_version_id, source);
  const materialDriftQuery = useMaterialCatalogDriftQuery(
    project.id,
    project.active_version_id,
    source,
    query.isSuccess && hasCatalogOriginMaterials(query.data.project_materials),
  );
  const {
    dialog,
    setDialog,
    catalogPickerOpen,
    setCatalogPickerOpen,
    refreshMaterialId,
    setRefreshMaterialId,
    commandError,
    setCommandError,
    closeDialog,
    closeRefresh,
  } = useEnvelopeDialogs();
  const commandMutation = useEnvelopeCommandMutation(project.id, project.active_version_id);
  const commandJournal = useEnvelopeCommandJournal({
    projectId: project.id,
    versionId: project.active_version_id,
    source,
    slice: query.data,
    refetch: query.refetch,
    setCommandError,
  });
  const exportMutation = useEnvelopeHbjsonExportMutation(project.id, project.active_version_id);
  const phpp = useEnvelopePhppExport(project.id, project.active_version_id);
  const assemblyPdf = useAssemblyPdfExport({
    projectId: project.id,
    versionId: project.active_version_id,
    btNumber: project.bt_number,
    versionLabel: project.active_version?.name ?? "version",
    savedAssemblyCount: query.data?.saved_assembly_count,
    onError: setCommandError,
  });
  const importer = useEnvelopeHbjsonImport(project.id, project.active_version_id);
  const attachmentMutation = useEnvelopeAttachmentMutation({
    projectId: project.id,
    versionId: project.active_version_id,
    onError: setCommandError,
  });
  const { zoom, setZoom, hasSessionZoom } = useEnvelopeCanvasZoom();
  const fitZoom = useCallback(
    (nextZoom: number) => {
      setZoom((currentZoom) => (currentZoom === nextZoom ? currentZoom : nextZoom));
    },
    [setZoom],
  );
  const commandInFlightRef = useRef(false);
  const catalogMaterialsQuery = useMaterialsQuery(
    canEdit && dialog?.kind === "segment" && catalogPickerOpen,
  );
  // The catalog picker only offers active materials; filter the unified
  // fetch (which includes deactivated rows) down to active here.
  const activeCatalogMaterials = useMemo(
    () => (catalogMaterialsQuery.data ?? []).filter((m) => m.is_active),
    [catalogMaterialsQuery.data],
  );
  const subpath = envelopeSubpath(location.pathname, project.id);
  const isAssembliesRoute = isEnvelopeSubroute(subpath, "assemblies");
  const isMaterialsRoute = isEnvelopeSubroute(subpath, "materials");
  const isLegacySitePhotosRoute = subpath === "/site-photos" || subpath.startsWith("/site-photos/");
  const assemblyId = activeAssemblyIdFromSubpath(subpath);
  const assemblies = useMemo(
    () => naturalSortAssemblies(query.data?.assemblies ?? []),
    [query.data?.assemblies],
  );
  const activeAssembly = assemblyId
    ? (assemblies.find((assembly) => assembly.id === assemblyId) ?? null)
    : (assemblies[0] ?? null);
  const thermalQuery = useAssemblyThermalQuery(
    project.id,
    project.active_version_id,
    activeAssembly?.id ?? null,
    source,
    isAssembliesRoute && activeAssembly !== null,
  );
  const condensationQuery = useAssemblyCondensationQuery(
    project.id,
    project.active_version_id,
    activeAssembly?.id ?? null,
    source,
    showMoisture && isAssembliesRoute && activeAssembly !== null,
  );
  const driftByMaterialId = useMemo(
    () =>
      new Map(
        (materialDriftQuery.data?.materials ?? []).map((item) => [item.project_material_id, item]),
      ),
    [materialDriftQuery.data?.materials],
  );
  // Two numbers, because the banner links to the project-wide Materials tab:
  // the headline counts everything "Review all" will show, and the trailing
  // clause says how much of it is in the assembly currently on screen.
  const projectDriftCount = countProjectMaterialDrift(driftByMaterialId);
  const activeAssemblyDriftCount = activeAssembly
    ? countAssemblyMaterialDrift(activeAssembly, driftByMaterialId)
    : 0;
  const refreshMaterial = refreshMaterialId
    ? (query.data?.project_materials.find((material) => material.id === refreshMaterialId) ?? null)
    : null;
  const refreshDriftItem = refreshMaterialId
    ? (driftByMaterialId.get(refreshMaterialId) ?? null)
    : null;
  const condensationMaterial = condensationMaterialTarget
    ? (query.data?.project_materials.find(
        (material) => material.id === condensationMaterialTarget.id,
      ) ?? null)
    : null;

  const paintController = usePaintMode({
    canEdit,
    activeAssembly,
    applyCommand: (command) => applyCommand(command),
    commandPending: commandMutation.isPending,
  });

  if (subpath === "" || subpath === "/") {
    return (
      <Navigate
        to={{ pathname: envelopeAssembliesPath(project.id), search: location.search }}
        replace
      />
    );
  }

  if (isLegacySitePhotosRoute) {
    return (
      <Navigate
        to={{
          pathname: `/projects/${project.id}/documentation`,
          search: location.search,
          hash: "#envelope",
        }}
        replace
      />
    );
  }

  if (query.isLoading) return <EnvelopeLoadingState />;
  if (query.isError || !query.data) {
    return <EnvelopeErrorState message={errorMessage(query.error, "Could not load envelope.")} />;
  }

  if (isAssembliesRoute && !assemblyId && activeAssembly) {
    return (
      <Navigate
        to={{
          pathname: envelopeAssemblyPath(project.id, activeAssembly.id),
          search: location.search,
        }}
        replace
      />
    );
  }

  if (assemblyId && !activeAssembly && assemblies[0]) {
    return (
      <Navigate
        to={{
          pathname: envelopeAssemblyPath(project.id, assemblies[0].id),
          search: location.search,
        }}
        replace
      />
    );
  }

  if (!isAssembliesRoute && !isMaterialsRoute) {
    return (
      <Navigate
        to={{ pathname: envelopeAssembliesPath(project.id), search: location.search }}
        replace
      />
    );
  }

  // Field-level status writes render on click and queue behind the shared draft
  // write coordinator, so they never block the grid and are never dropped.
  // Structural commands stay awaited — they close dialogs, navigate, and change
  // the assembly list — but run on the same queue so the two cannot interleave.
  // `commandInFlightRef` therefore stays: on the awaited path it is a
  // double-submit guard for dialog actions, not a dropped-keystroke bug.
  async function applyCommand(command: EnvelopeCommand): Promise<boolean> {
    const current = query.data;
    if (!current) return false;
    setCommandError(null);
    if (commandJournal.submit(command)) return true;
    if (commandInFlightRef.current || commandMutation.isPending) return false;
    commandInFlightRef.current = true;
    try {
      const next = await commandJournal.enqueue(command.kind, () =>
        commandMutation.mutateAsync({ current, command }),
      );
      setDialog(null);
      const createdAssemblyId = createdAssemblyIdFromCommand(command, current, next);
      if (createdAssemblyId) {
        navigate({
          pathname: envelopeAssemblyPath(project.id, createdAssemblyId),
          search: location.search,
        });
      }
      return true;
    } catch (error) {
      setCommandError(errorMessage(error, "Envelope command failed."));
      return false;
    } finally {
      commandInFlightRef.current = false;
    }
  }

  // A batch gesture is one write: the whole run is journaled as a single entry
  // and leaves as one request, rather than N commands racing the queue.
  function applyCommandBatch(commands: EnvelopeCommand[]): void {
    if (commands.length === 0) return;
    setCommandError(null);
    if (commandJournal.submitAll(commands)) return;
    for (const command of commands) void applyCommand(command);
  }

  async function exportHbjson(): Promise<void> {
    const current = query.data;
    if (!current) return;
    if (!confirmDraftExport(current, "Download constructions")) return;
    setCommandError(null);
    try {
      await exportMutation.mutateAsync();
    } catch (error) {
      setCommandError(exportErrorDetails(error) ?? errorMessage(error, "Could not export HBJSON."));
    }
  }

  async function confirmImport(
    resolutions: ConstructionResolution[],
    materialResolutions: MaterialResolution[],
  ): Promise<void> {
    const pending = importer.plan;
    if (!pending) return;
    const applied = await applyCommand({
      kind: "import_envelope_constructions",
      file: pending.file,
      resolutions,
      material_resolutions: materialResolutions,
    });
    if (applied) importer.reset();
  }

  async function applyAttachmentChange(change: EnvelopeAttachmentChange): Promise<void> {
    const current = query.data;
    if (!current) return;
    setCommandError(null);
    await attachmentMutation.mutateAsync({ current, change });
  }

  // PDF/HBJSON/PHPP exports are bulk exports → editor-only in beta (CP-7); they
  // gate on `!isViewer` rather than `canEdit` so an editor browsing a locked
  // version can still export. Upload is a mutation → `canEdit`. Viewers get no
  // assembly-actions menu at all (every item is hidden for them).
  const assemblyActions = isViewer ? null : (
    <AppMenu label="Assembly actions">
      <AppMenuItem
        id="assembly-builder-export-pdf"
        icon={FileText}
        aria-disabled={query.data.saved_assembly_count === 0 ? true : undefined}
        closeOnSelect={query.data.saved_assembly_count !== 0}
        disabled={assemblyPdf.busy}
        onClick={() => void assemblyPdf.start(query.data)}
      >
        Download assemblies PDF
        {query.data.saved_assembly_count === 0 ? (
          <span className="assembly-pdf-action-note">No assemblies in the saved Version.</span>
        ) : null}
      </AppMenuItem>
      <AppMenuItem
        id="assembly-builder-export-hbjson"
        icon={Download}
        disabled={exportMutation.isPending}
        onClick={() => void exportHbjson()}
      >
        Download constructions HBJSON
      </AppMenuItem>
      <AppMenuItem
        id="assembly-builder-export-phpp"
        icon={FileSpreadsheet}
        disabled={phpp.busy}
        onClick={() => void phpp.start(query.data)}
      >
        Download in PHPP format
      </AppMenuItem>
      {canEdit ? (
        <AppMenuItem
          id="assembly-builder-import-hbjson"
          icon={Upload}
          disabled={importer.previewing}
          onClick={importer.openFilePicker}
        >
          Upload constructions HBJSON
        </AppMenuItem>
      ) : null}
    </AppMenu>
  );

  return (
    <section
      id="envelope-assembly-builder-panel"
      className="tab-panel envelope-panel"
      aria-label="Assembly Builder"
    >
      <AppSubTabs
        id="envelope-subtabs"
        ariaLabel="Envelope views"
        actions={
          <ThermalStandardSelect
            projectId={project.id}
            versionId={project.active_version_id}
            source={source}
            canEdit={canEdit}
            busy={commandMutation.isPending}
            onChange={(thermalStandard) =>
              void applyCommand({ kind: "set_thermal_standard", thermal_standard: thermalStandard })
            }
          />
        }
      >
        <AppSubTabLink
          to={{ pathname: envelopeAssembliesPath(project.id), search: location.search }}
        >
          Assemblies
        </AppSubTabLink>
        <AppSubTabLink
          to={{
            pathname: envelopeMaterialsPath(project.id),
            search: location.search,
          }}
        >
          Materials
        </AppSubTabLink>
      </AppSubTabs>
      <input
        ref={importer.inputRef}
        type="file"
        accept=".hbjson,.json,application/json"
        hidden
        onChange={(event) => void importer.onFileChange(event)}
      />
      <div className="envelope-body">
        {importer.error ? (
          <p className="form-error" role="alert">
            {importer.error}
          </p>
        ) : null}
        {phpp.error ? (
          <p className="form-error" role="alert">
            {phpp.error}
          </p>
        ) : null}
        {projectDriftCount > 0 && isAssembliesRoute ? (
          <div className="envelope-command-banner" role="status">
            <span>
              {materialReviewBannerLabel(projectDriftCount)}
              {activeAssemblyDriftCount > 0
                ? ` · ${activeAssemblyDriftCount} used in this assembly`
                : ""}
              .
            </span>
            <NavLink
              className="text-button"
              to={{ pathname: envelopeMaterialsPath(project.id), search: location.search }}
            >
              Review all
            </NavLink>
          </div>
        ) : null}
        {isMaterialsRoute ? (
          <MaterialsPanel
            materials={query.data.project_materials}
            driftByMaterialId={driftByMaterialId}
            projectId={project.id}
            isViewer={isViewer}
            canEdit={canEdit}
            busy={commandMutation.isPending || attachmentMutation.isPending}
            error={commandError}
            onCommand={(command) => void applyCommand(command)}
            onCommandBatch={applyCommandBatch}
            onAttachmentChange={(args) => applyAttachmentChange(args)}
            onRefreshMaterial={setRefreshMaterialId}
          />
        ) : assemblies.length === 0 || !activeAssembly ? (
          <div>
            {!isViewer ? <div className="envelope-empty-actions">{assemblyActions}</div> : null}
            <EnvelopeEmptyState />
            {canEdit ? (
              <button
                type="button"
                className="primary-button envelope-empty-action"
                onClick={() => setDialog({ kind: "create-assembly" })}
              >
                New assembly
              </button>
            ) : null}
          </div>
        ) : (
          <AssemblyWorkspace
            projectId={project.id}
            assemblies={assemblies}
            activeAssembly={activeAssembly}
            materials={query.data.project_materials}
            search={searchParams}
            zoom={zoom}
            autoFitOnMount={!hasSessionZoom}
            canEdit={canEdit}
            showMoisture={showMoisture}
            thermal={thermalQuery.data ?? null}
            thermalLoading={thermalQuery.isFetching}
            condensation={condensationQuery.data ?? null}
            condensationLoading={condensationQuery.isFetching}
            condensationUnavailable={condensationQuery.isError}
            commandBusy={commandMutation.isPending}
            paint={paintController}
            actions={assemblyActions}
            onAddAssembly={() => setDialog({ kind: "create-assembly" })}
            onRenameActive={(name) =>
              void applyCommand({
                kind: "rename_assembly",
                assembly_id: activeAssembly.id,
                name,
              })
            }
            onOpenCondensation={() => setCondensationOpen(true)}
            onZoomIn={() => setZoom(nextZoomStep)}
            onZoomOut={() => setZoom(previousZoomStep)}
            onFitZoom={fitZoom}
            onRename={(assembly, name) =>
              void applyCommand({
                kind: "rename_assembly",
                assembly_id: assembly.id,
                name,
              })
            }
            onTypeChange={(assembly) => setDialog({ kind: "type-assembly", assembly })}
            onDuplicate={(assembly) => setDialog({ kind: "duplicate-assembly", assembly })}
            onDelete={(assembly) => setDialog({ kind: "delete-assembly", assembly })}
            onExteriorConditionChange={(exteriorCondition) =>
              void applyCommand({
                kind: "update_assembly_exterior_condition",
                assembly_id: activeAssembly.id,
                exterior_condition: exteriorCondition,
              })
            }
            onFlipOrientation={() =>
              void applyCommand({ kind: "flip_orientation", assembly_id: activeAssembly.id })
            }
            onFlipLayers={() =>
              void applyCommand({ kind: "flip_layers", assembly_id: activeAssembly.id })
            }
            onFlipSegments={() =>
              void applyCommand({ kind: "flip_segments", assembly_id: activeAssembly.id })
            }
            onDeleteLayer={(layer) =>
              setDialog({ kind: "delete-layer", assembly: activeAssembly, layer })
            }
            onUpdateLayerThickness={(layer, thicknessMm) =>
              void applyCommand({
                kind: "update_layer_thickness",
                assembly_id: activeAssembly.id,
                layer_id: layer.id,
                thickness_mm: thicknessMm,
              })
            }
            onAddLayer={(layer, position) =>
              setDialog({ kind: "add-layer", assembly: activeAssembly, layer, position })
            }
            onSegmentActivate={(layer, segment) =>
              // Editors get the material-editing picker; viewers and
              // locked-version editors get the read-only detail (CP-5).
              setDialog(
                canEdit
                  ? { kind: "segment", assembly: activeAssembly, layer, segment }
                  : { kind: "segment-detail", layer, segment },
              )
            }
            onAddSegment={(layer, segment, position) =>
              setDialog({
                kind: "add-segment",
                assembly: activeAssembly,
                layer,
                segment,
                position,
              })
            }
          >
            {commandError && !dialog ? (
              <p className="form-error" role="alert">
                {commandError}
              </p>
            ) : null}
          </AssemblyWorkspace>
        )}
      </div>
      <EnvelopeEditorDialogs
        dialog={dialog}
        materials={query.data.project_materials}
        catalogMaterials={activeCatalogMaterials}
        catalogMaterialsLoading={catalogMaterialsQuery.isFetching}
        busy={commandMutation.isPending}
        error={commandError}
        onOpenCatalogPicker={() => setCatalogPickerOpen(true)}
        onClose={closeDialog}
        onReplaceDialog={setDialog}
        onCommand={(command) => void applyCommand(command)}
      />
      {showMoisture && condensationOpen && activeAssembly ? (
        <CondensationRiskModal
          projectId={project.id}
          assembly={activeAssembly}
          materials={query.data.project_materials}
          result={condensationQuery.data ?? null}
          loading={condensationQuery.isFetching}
          error={
            condensationQuery.isError
              ? errorMessage(
                  condensationQuery.error,
                  "Could not load the condensation risk screen.",
                )
              : null
          }
          canEdit={canEdit}
          commandBusy={commandMutation.isPending}
          commandError={commandError}
          onClose={() => setCondensationOpen(false)}
          onEditMaterial={(materialId, focus) => {
            setCondensationOpen(false);
            setCondensationMaterialTarget({ id: materialId, focus });
          }}
          onUpdateSettings={(settings) =>
            applyCommand({ kind: "set_condensation_settings", settings })
          }
        />
      ) : null}
      {condensationMaterial ? (
        <ProjectMaterialEditorModal
          material={condensationMaterial}
          busy={commandMutation.isPending}
          error={commandError}
          initialFocus={condensationMaterialTarget?.focus}
          onClose={() => setCondensationMaterialTarget(null)}
          onCommand={(command) => {
            void applyCommand(command).then((applied) => {
              if (!applied) return;
              setCondensationMaterialTarget(null);
              setCondensationOpen(true);
            });
          }}
        />
      ) : null}
      {refreshMaterial && materialHasCatalogAction(refreshDriftItem) ? (
        <MaterialDriftDialog
          material={refreshMaterial}
          item={refreshDriftItem}
          busy={commandMutation.isPending}
          error={commandError}
          onClose={closeRefresh}
          // Applying is the end of the task: close on success. Leaving it open
          // re-rendered the now-in-sync material as a "no differences, confirm?"
          // prompt — a dead end the user had to cancel out of.
          onCommand={(command) => {
            void applyCommand(command).then((applied) => {
              if (applied) closeRefresh();
            });
          }}
        />
      ) : null}
      {importer.plan ? (
        <ImportConstructionsDialog
          plan={importer.plan.preview}
          busy={commandMutation.isPending}
          error={commandError}
          onClose={importer.reset}
          onConfirm={(resolutions, materialResolutions) =>
            void confirmImport(resolutions, materialResolutions)
          }
        />
      ) : null}
      {phpp.blocked ? (
        <PhppExportWarningDialog
          blocked={phpp.blocked}
          busy={phpp.busy}
          error={phpp.error}
          onClose={phpp.reset}
          onConfirm={() => void phpp.confirm()}
        />
      ) : null}
    </section>
  );
}

function createdAssemblyIdFromCommand(
  command: EnvelopeCommand,
  current: EnvelopeReadResponse,
  next: EnvelopeReadResponse,
): string | null {
  if (command.kind !== "create_assembly" && command.kind !== "duplicate_assembly") return null;
  const currentAssemblyIds = new Set(current.assemblies.map((assembly) => assembly.id));
  return next.assemblies.find((assembly) => !currentAssemblyIds.has(assembly.id))?.id ?? null;
}
