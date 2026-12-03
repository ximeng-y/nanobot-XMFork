import { useMemo, useState, type ComponentProps } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import type { SendAttachment } from "@/hooks/useNanobotStream";
import { ComposerDraftStore } from "@/lib/composer-draft";
import type { ConversationAttachmentRef, UIMessage } from "@/lib/types";

import { ThreadComposer } from "./ThreadComposer";

type ComposerSupportProps = Pick<
  ComponentProps<typeof ThreadComposer>,
  "ingressLimits" | "workspaceScope" | "onInspectAttachment" | "onTranscribeAudio"
>;

export interface MessageEditorProps extends ComposerSupportProps {
  message: UIMessage;
  attachmentRefs: ConversationAttachmentRef[];
  onSaveUser: (
    content: string,
    images: SendAttachment[],
    retainedRefs: string[],
  ) => Promise<void>;
  onSaveAssistant: (content: string) => Promise<void>;
  onClose: () => void;
  busy?: boolean;
  inputAriaLabel?: string;
}

function attachmentLabel(ref: ConversationAttachmentRef): string {
  const pathName = ref.path?.split(/[\\/]/).filter(Boolean).at(-1);
  return ref.name?.trim() || ref.managed_id?.trim() || pathName || ref.token;
}

export function MessageEditor({
  message,
  attachmentRefs,
  onSaveUser,
  onSaveAssistant,
  onClose,
  busy = false,
  inputAriaLabel,
  ingressLimits,
  workspaceScope,
  onInspectAttachment,
  onTranscribeAudio,
}: MessageEditorProps) {
  const { t } = useTranslation();
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const [retainedRefs, setRetainedRefs] = useState(attachmentRefs);
  const [assistantText, setAssistantText] = useState(message.content);
  const draftKey = `message-editor:${message.nodeId ?? message.id}:${message.role}`;
  const draftStore = useMemo(() => {
    const store = new ComposerDraftStore();
    store.set(draftKey, {
      text: message.content,
      attachments: [],
      sessionMentions: [],
      quotedContext: null,
    }, false);
    return store;
  }, [draftKey, message.content]);

  const interactionDisabled = busy || saving;
  const removeRef = (token: string) => {
    if (interactionDisabled) return;
    setRetainedRefs((current) => current.filter((ref) => ref.token !== token));
  };
  const requestClose = () => {
    if (!saving) onClose();
  };

  const saveUser = async (content: string, images?: SendAttachment[]) => {
    if (interactionDisabled) return false;
    setSaving(true);
    setFailed(false);
    try {
      await onSaveUser(content, images ?? [], retainedRefs.map((ref) => ref.token));
      onClose();
      return true;
    } catch {
      setFailed(true);
      return false;
    } finally {
      setSaving(false);
    }
  };

  const saveAssistant = async () => {
    if (interactionDisabled || !assistantText.trim()) return;
    setSaving(true);
    setFailed(false);
    try {
      await onSaveAssistant(assistantText);
      onClose();
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  };

  const titleKey = message.role === "user"
    ? "thread.messageEditUserTitle"
    : "thread.messageEditAssistantTitle";

  return (
    <Dialog open onOpenChange={(open) => {
      if (!open) requestClose();
    }}>
      <DialogContent className="max-w-2xl" aria-busy={saving}>
        <DialogHeader>
          <DialogTitle>{t(titleKey)}</DialogTitle>
        </DialogHeader>
        {message.role === "user" ? (
          <div className="space-y-4">
            <p className="text-sm text-muted-foreground">
              {t("thread.messageEditUserHint")}
            </p>
            {retainedRefs.length > 0 ? (
              <div className="space-y-2">
                <p className="text-sm font-medium">
                  {t("thread.messageEditExistingAttachments")}
                </p>
                <ul className="space-y-2">
                  {retainedRefs.map((ref) => (
                    <li
                      key={ref.token}
                      className="flex items-center justify-between gap-3 rounded-md border px-3 py-2 text-sm"
                    >
                      <span className="min-w-0 truncate">{attachmentLabel(ref)}</span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        disabled={interactionDisabled}
                        aria-label={t("thread.messageEditRemoveAttachment")}
                        onClick={() => removeRef(ref.token)}
                      >
                        {t("thread.messageEditRemoveAttachment")}
                      </Button>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            <ThreadComposer
              draftKey={draftKey}
              draftStore={draftStore}
              persistDraft={false}
              onSend={saveUser}
              disabled={interactionDisabled}
              hasExternalAttachments={retainedRefs.length > 0}
              placeholder={t("thread.messageEditUserHint")}
              inputAriaLabel={inputAriaLabel ?? t("thread.messageEditUserTitle")}
              ingressLimits={ingressLimits}
              workspaceScope={workspaceScope}
              onInspectAttachment={onInspectAttachment}
              onTranscribeAudio={onTranscribeAudio}
            />
            {failed ? (
              <p role="alert" className="text-sm text-destructive">
                {t("thread.messageOperationFailed")}
              </p>
            ) : null}
            <div className="flex justify-end">
              <Button type="button" variant="outline" disabled={saving} onClick={requestClose}>
                {t("thread.messageEditCancel")}
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <p className="text-sm text-muted-foreground">
              {t("thread.messageEditAssistantHint")}
            </p>
            <Textarea
              value={assistantText}
              onChange={(event) => {
                setAssistantText(event.target.value);
                setFailed(false);
              }}
              disabled={interactionDisabled}
              aria-label={inputAriaLabel ?? t("thread.messageEditAssistantTitle")}
              className="min-h-48 resize-y"
            />
            {failed ? (
              <p role="alert" className="text-sm text-destructive">
                {t("thread.messageOperationFailed")}
              </p>
            ) : null}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" disabled={saving} onClick={requestClose}>
                {t("thread.messageEditCancel")}
              </Button>
              <Button
                type="button"
                disabled={interactionDisabled || !assistantText.trim()}
                onClick={() => void saveAssistant()}
              >
                {t("thread.messageEditSave")}
              </Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
