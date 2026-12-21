/**
 * The components the design-system export publishes, in card order.
 *
 * `story` is the story file under src/features/shared/components/. Every story
 * file there must appear here: scripts/build_design_system.py fails on one that
 * does not. `group` sections the cards, `height` is the card's starting height
 * in px, and `stories` limits the preview to the named story exports (default:
 * all of them).
 */
export const catalog = [
	{ name: 'Button', story: 'Button/Button.stories.jsx', group: 'Actions', height: 640 },
	{ name: 'Link', story: 'Link/Link.stories.jsx', group: 'Actions', height: 480 },
	{ name: 'SegmentButton', story: 'SegmentButton/SegmentButton.stories.jsx', group: 'Actions', height: 360 },

	{ name: 'TextField', story: 'TextField/TextField.stories.jsx', group: 'Inputs', height: 900 },
	{ name: 'EditorField', story: 'EditorField/EditorField.stories.jsx', group: 'Inputs', height: 900 },
	{ name: 'Dropdown', story: 'Dropdown/Dropdown.stories.jsx', group: 'Inputs', height: 800 },
	{ name: 'DateChooserField', story: 'DateChooserField/DateChooserField.stories.jsx', group: 'Inputs', height: 360 },
	{ name: 'CheckboxButton', story: 'CheckboxButton/CheckboxButton.stories.jsx', group: 'Inputs', height: 420 },
	{ name: 'CheckboxGroup', story: 'CheckboxGroup/CheckboxGroup.stories.jsx', group: 'Inputs', height: 700 },
	{ name: 'RadioButton', story: 'RadioButton/RadioButton.stories.jsx', group: 'Inputs', height: 420 },
	{ name: 'Switch', story: 'Switch/Switch.stories.jsx', group: 'Inputs', height: 420 },
	{ name: 'TabView', story: 'TabView/TabView.stories.jsx', group: 'Inputs', height: 640 },
	{ name: 'MediaDropzone', story: 'MediaDropzone/MediaDropzone.stories.jsx', group: 'Inputs', height: 640 },
	{ name: 'YearChooserField', story: 'YearChooserField/YearChooserField.stories.jsx', group: 'Inputs', height: 1100 },
	{ name: 'UploadMedia', story: 'UploadMedia/UploadMedia.stories.jsx', group: 'Inputs', height: 2500 },

	{ name: 'Text', story: 'Text/Text.stories.jsx', group: 'Typography', height: 900 },
	{ name: 'LinkifiedText', story: 'LinkifiedText/LinkifiedText.stories.jsx', group: 'Typography', height: 320 },

	{ name: 'Avatar', story: 'Avatar/Avatar.stories.jsx', group: 'Display', height: 480 },
	{ name: 'Badge', story: 'Badge/Badge.stories.jsx', group: 'Display', height: 260 },
	{ name: 'Card', story: 'Card/Card.stories.jsx', group: 'Display', height: 640 },
	{ name: 'DataTable', story: 'DataTable/DataTable.stories.jsx', group: 'Display', height: 640 },
	{ name: 'Disclosure', story: 'Disclosure/Disclosure.stories.jsx', group: 'Display', height: 320 },
	{ name: 'Icon', story: 'Icon/Icon.stories.jsx', group: 'Display', height: 200 },
	{ name: 'LineChart', story: 'LineChart/LineChart.stories.jsx', group: 'Display', height: 900 },
	{ name: 'MovieItem', story: 'MovieItem/MovieItem.stories.jsx', group: 'Display', height: 640 },
	{ name: 'ProgressBar', story: 'ProgressBar/ProgressBar.stories.jsx', group: 'Display', height: 320 },
	{ name: 'SquareImage', story: 'SquareImage/SquareImage.stories.jsx', group: 'Display', height: 520 },
	{ name: 'Statistic', story: 'Statistic/Statistic.stories.jsx', group: 'Display', height: 420 },
	{ name: 'TextAlert', story: 'TextAlert/TextAlert.stories.jsx', group: 'Display', height: 200 },
	{ name: 'UserRoleBadge', story: 'UserRoleBadge/UserRoleBadge.stories.jsx', group: 'Display', height: 260 },

	{ name: 'Breadcrumbs', story: 'Breadcrumbs/Breadcrumbs.stories.jsx', group: 'Navigation', height: 160 },
	{ name: 'Pagination', story: 'Pagination/Pagination.stories.jsx', group: 'Navigation', height: 260 },

	{ name: 'UploadMediaItem', story: 'UploadMediaItem/UploadMediaItem.stories.jsx', group: 'Feedback', height: 720 },

	{
		name: 'Dialog',
		story: 'Dialog/Dialog.stories.jsx',
		group: 'Overlays',
		height: 420,
		stories: ['OpenPreview'],
	},
	{
		name: 'ConfirmationDialog',
		story: 'ConfirmationDialog/ConfirmationDialogContent.stories.jsx',
		group: 'Overlays',
		height: 420,
		stories: ['OpenPreview'],
	},
	{
		name: 'UnsavedChangesDialog',
		story: 'UnsavedChangesDialog/UnsavedChangesDialog.stories.jsx',
		group: 'Overlays',
		height: 420,
		stories: ['OpenPreview'],
	},
	{
		name: 'ResumeUploadDialog',
		story: 'ResumeUploadDialog/ResumeUploadDialog.stories.jsx',
		group: 'Overlays',
		height: 420,
		stories: ['OpenPreview'],
	},
	{
		name: 'PasswordDialog',
		story: 'PasswordDialog/PasswordDialog.stories.jsx',
		group: 'Overlays',
		height: 520,
		stories: ['OpenPreview'],
	},
	{
		name: 'RestrictedMediaGate',
		story: 'RestrictedMediaGate/RestrictedMediaGate.stories.jsx',
		group: 'Overlays',
		height: 520,
	},
	{ name: 'Popup', story: 'Popup/Popup.stories.jsx', group: 'Overlays', height: 480 },
	{ name: 'Tooltip', story: 'Tooltip/Tooltip.stories.jsx', group: 'Overlays', height: 360 },
];
