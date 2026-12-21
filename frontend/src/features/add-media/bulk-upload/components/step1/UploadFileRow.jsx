import { UploadMediaItem } from '../../../../shared/components';
import { signInUrl } from '../../../../shared/utils/signInUrl';
import { useBulkUploadActions } from '../../BulkUploadActionsContext';

/**
 * One file row in Step 1. Delegates rendering to the shared `UploadMediaItem`
 * (same component the single-upload flow uses), wiring its per-status actions
 * to the bulk upload engine. Status strings (uploading/paused/file-needed/complete/failed)
 * map 1:1 to the store's UPLOAD_STATUS values; a row's `error` replaces the
 * default status text.
 */
export function UploadFileRow({ file }) {
	const { pause, resume, cancel, retry, selectFileAgain, reupload, deleteFile } = useBulkUploadActions();
	const { id, name, sizeBytes, uploadStatus, progress, error, awaitingSignIn } = file;

	return (
		<li>
			<UploadMediaItem
				className="p-3 sm:p-4"
				title={name}
				fileSize={sizeBytes}
				status={uploadStatus}
				// A paused row carries a message only while it waits for the user to sign in again.
				statusText={error || undefined}
				signInHref={awaitingSignIn ? signInUrl() : undefined}
				progress={progress}
				onPause={() => pause(id)}
				onContinue={() => resume(id)}
				onCancel={() => cancel(id)}
				onRetry={() => retry(id)}
				onSelectFile={(selected) => selectFileAgain(id, selected)}
				onReupload={() => reupload(id)}
				onDelete={() => deleteFile(id)}
			/>
		</li>
	);
}
