import { ProgressStage, type ProgressEvent } from '../remote/schemas.js';

const stageMessages: Record<ProgressStage, string> = {
  [ProgressStage.QUEUED]: 'Starting the rebuild',
  [ProgressStage.CHECKING_HOST]: 'Checking host ownership and resources',
  [ProgressStage.PREPARING_HOST]: 'Preparing host packages and Incus',
  [ProgressStage.FETCHING_IMAGE]: 'Fetching the workspace image',
  [ProgressStage.DELETING_WORKSPACE]: 'Stopping and deleting the old workspace',
  [ProgressStage.CONFIGURING_POLICY]: 'Configuring workspace isolation',
  [ProgressStage.CREATING_WORKSPACE]: 'Creating the workspace',
  [ProgressStage.STARTING_WORKSPACE]: 'Starting the workspace',
  [ProgressStage.WAITING_NETWORK]: 'Waiting for the workspace network',
  [ProgressStage.CHECKING_CONFINEMENT]: 'Checking container confinement',
  [ProgressStage.INSTALLING_PACKAGES]: 'Installing workspace packages',
  [ProgressStage.INSTALLING_NIX]: 'Installing Nix',
  [ProgressStage.BUILDING_TOOLBOX]: 'Building the Nix toolbox',
  [ProgressStage.INSTALLING_PI_DEPENDENCIES]: 'Installing Pi dependencies',
  [ProgressStage.APPLYING_CONFIGURATION]: 'Applying workspace configuration',
  [ProgressStage.INSTALLING_REX]: 'Installing Rex',
  [ProgressStage.CONFIGURING_DOCKER]: 'Configuring Docker',
  [ProgressStage.CHECKING_READINESS]: 'Checking workspace readiness',
  [ProgressStage.PUBLISHING_CONNECTION]: 'Preparing workspace connection details',
  [ProgressStage.COMPLETE]: 'Remote workspace rebuild completed',
  [ProgressStage.FAILED]: 'Workspace rebuild failed',
  [ProgressStage.INTERRUPTED]: 'Workspace rebuild was interrupted',
};

export function formatRebuildProgress(progress: Pick<ProgressEvent, 'stage' | 'elapsedSeconds' | 'stageElapsedSeconds'>): string {
  const duration = (seconds: number) => `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`;
  return `${stageMessages[progress.stage]} (${duration(progress.elapsedSeconds)} elapsed; ${duration(progress.stageElapsedSeconds)} in this stage).`;
}
