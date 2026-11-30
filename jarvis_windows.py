"""Jarvis Windows Controller V8.8.7 (+ correctif V8.13) — module local, no network/LLM.
V8.13 : une fenêtre désignée par son NUMÉRO est laissée au module des fenêtres de jarvis_chat.py.
All mutations are explicit, confirmed and checked. Windows-specific execution only.
"""
import os
import re
import time
import unicodedata
import logging
import json
import threading
from pathlib import Path


def norm(value):
    value = unicodedata.normalize('NFKD', str(value).lower())
    value = ''.join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r'[^a-z0-9 ]+', ' ', value)
    return re.sub(r'\s+', ' ', value).strip()


def process_name(hwnd):
    """Read executable basename from the HWND PID; no WMI/PowerShell."""
    if os.name != 'nt':
        return ''
    import ctypes
    from ctypes import wintypes
    user32=ctypes.WinDLL('user32',use_last_error=True)
    kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
    pid=wintypes.DWORD()
    user32.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd),ctypes.byref(pid))
    if not pid.value:
        return ''
    PROCESS_QUERY_LIMITED_INFORMATION=0x1000
    kernel32.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel32.OpenProcess.restype=wintypes.HANDLE
    handle=kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,False,pid.value)
    if not handle:
        return ''
    try:
        kernel32.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
        buffer=ctypes.create_unicode_buffer(32768)
        length=wintypes.DWORD(len(buffer))
        if kernel32.QueryFullProcessImageNameW(handle,0,buffer,ctypes.byref(length)):
            return Path(buffer.value).name.lower()
    finally:
        kernel32.CloseHandle.argtypes=[wintypes.HANDLE]
        kernel32.CloseHandle(handle)
    return ''


def notepad_candidates(windows):
    matches=[]
    for hwnd,title in windows:
        if re.search(r'\b(bloc notes|notepad)\b',norm(title)) or process_name(hwnd)=='notepad.exe':
            matches.append((hwnd,title))
    return matches


def target_matches(query, windows):
    q=norm(query)
    if q in ('bloc notes','bloc note','blocknode','blocknotes','notepad'):
        return notepad_candidates(windows)
    if len(q)<3:
        return []
    exact=[(h,t) for h,t in windows if norm(t)==q]
    if exact:
        return exact
    return [(h,t) for h,t in windows if q in norm(t)]


class WindowsController:
    def __init__(self):
        self.pending={}
        self.last_text={}
        self._lock=threading.RLock()

    def _expire(self,cid):
        item=self.pending.get(cid)
        if item and time.monotonic()-item['created']>120:
            self.pending.pop(cid,None)
            return True
        return False

    def _confirm(self,cid,windows,activate,type_text,roots):
        item=self.pending.pop(cid)
        kind=item['kind']
        if kind=='activate':
            hwnd,title=item['hwnd'],item['title']
            if dict(windows()) .get(hwnd)!=title:
                return 'Activation annulée : fenêtre disparue ou titre modifié.'
            return activate(hwnd,title)
        if kind=='type':
            matches=notepad_candidates(windows())
            if len(matches)!=1:
                return 'Écriture annulée : plusieurs fenêtres Bloc-notes ou aucune. Ferme les doublons ou indique une fenêtre précise.'
            hwnd,title=matches[0]
            if hwnd != item.get('hwnd'):
                return 'Écriture annulée : la fenêtre Bloc-notes a changé depuis la confirmation.'
            result=type_text(item['text'],hwnd,title)
            if result.startswith(str(len(item['text']))+' caractères'):
                self.last_text[cid]=item['text']
            return result
        if kind=='save':
            path,text=item['path'],item['text']
            try:
                allowed=[Path(p).resolve() for p in roots().values() if p]
                if path.parent.resolve() not in allowed or path.is_symlink():
                    return 'Création refusée : destination non autorisée.'
                with path.open('x',encoding='utf-8',newline='') as fh:
                    fh.write(text)
                if path.read_text(encoding='utf-8')==text:
                    self.last_text[cid]=text
                    return f'Fichier créé et contenu vérifié : {path}'
                return 'Fichier créé, mais lecture de vérification non conforme.'
            except OSError as exc:
                return f'Création refusée ou échouée : {exc}'
        return 'Opération inconnue : aucune action.'

    def _log(self, cid, intent, status, elapsed, detail=''):
        # Never log document content, only length and routing metadata.
        logging.getLogger('jarvis.windows').info(json.dumps({
            'conversation': str(cid), 'intent': intent, 'status': status,
            'duration_ms': round(elapsed*1000,1), 'detail': str(detail)[:120]
        }, ensure_ascii=False))

    def handle(self,cid,message,windows,activate,type_text,roots):
        """Deterministic allowlist. Returns None only when clearly NOT a Windows action."""
        start=time.monotonic()
        with self._lock:
            try:
                result=self._handle_locked(cid,message,windows,activate,type_text,roots)
                self._log(cid, 'windows', 'handled' if result is not None else 'other',time.monotonic()-start)
                return result
            except Exception as exc:
                self._log(cid,'windows','error',time.monotonic()-start,type(exc).__name__)
                return 'Action Windows interrompue : erreur interne. Aucune réussite confirmée.'

    def _handle_locked(self,cid,message,windows,activate,type_text,roots):
        n=norm(message)
        expired=self._expire(cid)
        affirmative=('oui','confirme','je confirme','ok','d accord','vas y','oui je confirme')
        negative=('annule','annuler','non','stop','laisse tomber')
        if n in negative and cid in self.pending:
            self.pending.pop(cid,None)
            return 'Opération Windows annulée.'
        if n in affirmative:
            if cid in self.pending:
                return self._confirm(cid,windows,activate,type_text,roots)
            if expired:
                return 'Confirmation expirée : reformule la demande.'
            return None
        if cid in self.pending:
            self.pending.pop(cid,None)
        # File creation has priority over generic "écris" or "ouvre".
        file_verb=re.match(r'^(?:jarvis )?(?:cree|creer|prepare|preparer|enregistre|enregistrer|sauvegarde|sauvegarder)\b',n)
        if file_verb and re.search(r'\b(?:fichier|texte|note)\b',n):
            return self._file_request(cid,message,roots)
        # Explicit writing: preserve original bytes and never reinterpret as activation.
        writing=re.match(r'^(?:jarvis[ ,]*)?(?:ecris|ecrire|tape|taper|saisis|saisir)\b',n)
        if writing:
            original=re.match(r'(?is)^\s*(?:jarvis[ ,]*)?(?:écris|ecris|écrire|ecrire|tape|taper|saisis|saisir)(?:\s+(?:dans|sur)\s+(?:le\s+)?(?:bloc[ -]?notes?|blocknode|notepad))?\s*[: ,]+\s*(.+?)\s*$',message)
            if not original:
                return 'Écriture non comprise : précise « Écris dans le Bloc-notes : ton texte ». Aucune action.'
            content=original.group(1).strip(' \t\r\n«»"')
            if not content or len(content)>2000:
                return 'Texte vide ou trop long (2 000 caractères maximum).'
            matches=notepad_candidates(windows())
            if not matches:
                return ("Je n'écris nulle part : aucun Bloc-notes n'est ouvert. Dis « ouvre le Bloc-notes et écris : ton texte », "
                        "ou ouvre-le d'abord. Rien n'a été écrit.")
            if len(matches)!=1:
                return (f'Écriture annulée : {len(matches)} fenêtres Bloc-notes sont ouvertes et je ne sais pas encore choisir. '
                        'Ferme les doublons puis redis-le. Rien n\'a été écrit.')
            self.pending[cid]={'kind':'type','text':content,'hwnd':matches[0][0], 'title':matches[0][1],'created':time.monotonic()}
            return f'Je peux écrire {len(content)} caractères dans « {matches[0][1]} ». Confirme par « oui » ou « annule ».'
        # Activation must be explicit, not just presence of app name.
        if re.match(r'^(?:jarvis )?(?:mets?|mettre|passe|passer|active|activer|bascule|basculer|ramene|ramener)\b',n):
            if not re.search(r'\b(?:premier plan|devant|fenetre|bloc notes|notepad|blocknode)\b',n):
                return None
            # V8.13 : « fenêtre 5 », « fenêtre numéro 5 », « la deuxième fenêtre » désignent une ligne de la
            # liste numérotée affichée par Jarvis ; ce module ne compare que des titres : il laisse faire.
            if (re.search(r'\b(?:fenetre|numero|no|n)\s*(?:numero|no|n)?\s*\d{1,2}\b',n)
                    or re.search(r'\b(?:premiere|deuxieme|seconde|troisieme|quatrieme|cinquieme|sixieme|'
                                 r'septieme|huitieme|neuvieme|dixieme)\s+fenetre\b',n)):
                return None
            if re.search(r'\b(?:bloc notes|bloc note|notepad|blocknode)\b',n):
                query='bloc notes'
            else:
                query=re.sub(r'\b(?:jarvis|mets?|mettre|passe|passer|active|activer|bascule|basculer|ramene|ramener|la|le|les|fenetre|application|logiciel|au|premier|plan|devant|moi|s|il|te|plait|stp)\b',' ',n).strip()
            matches=target_matches(query,windows())
            if len(matches)!=1:
                return f'Activation non effectuée : {len(matches)} fenêtre(s) correspondante(s).'
            hwnd,title=matches[0]
            return activate(hwnd,title)  # reversible and explicitly requested
        # Ambiguous file-related requests must fail closed, not fall through to older handlers/LLM.
        if file_verb:
            return 'Action fichier non comprise. Précise le nom, le dossier et le contenu.'
        return None

    def _file_request(self,cid,message,roots):
        # Supports both orders: "nommé X sur mon Bureau avec le contenu : Y" and
        # "nommé X dans Documents avec le contenu : Y".
        raw=re.sub(r'^\s*(?:jarvis[, ]+)?','',message,flags=re.I)
        m=re.match(r'(?is)^(?:crée|cree|créer|creer|prépare|prepare|enregistre|enregistrer|sauvegarde|sauvegarder)\s+(?:un\s+|une\s+)?(?:fichier\s+)?(?:texte\s+)?(?:nomm[ée]|appel[ée]|sous\s+le\s+nom)\s+(.+?)\s+(?:sur|dans)\s+(?:mon|ma|mes|le|la|les)?\s*(Bureau|Desktop|Documents?)\s+(?:avec\s+(?:le\s+)?(?:contenu|texte)\s*[:：]?|qui\s+contient\s*[:：]?)\s*(.+)$',raw)
        if not m:
            return 'Création non comprise. Exemple : Crée un fichier texte nommé Essai.txt sur mon Bureau avec le contenu : Bonjour.'
        filename,location,content=(x.strip() for x in m.groups())
        filename=filename.strip(' «»"\'')
        content=content.strip()
        if not filename.lower().endswith('.txt'):
            filename+='.txt'
        if (not re.fullmatch(r'[\w .()\-]{1,95}\.txt',filename,re.UNICODE)
            or filename.startswith('.') or filename.endswith(' ') or filename.split('.')[0].upper() in
            {'CON','PRN','AUX','NUL','COM1','COM2','LPT1','LPT2'}):
            return 'Nom de fichier refusé : nom simple .txt uniquement.'
        if not content or len(content)>10000:
            return 'Contenu vide ou trop long (10 000 caractères maximum).'
        key='documents' if norm(location).startswith('document') else 'bureau'
        directory=roots().get(key)
        if not directory or not Path(directory).is_dir():
            return 'Dossier de destination introuvable : aucun fichier créé.'
        path=Path(directory)/filename
        if path.exists() or path.is_symlink():
            return 'Le fichier existe déjà ou est un lien : aucun écrasement.'
        self.pending[cid]={'kind':'save','path':path,'text':content,'created':time.monotonic()}
        return f'Je peux créer « {path} » avec {len(content)} caractères. Confirme par « oui » ou « annule ».'
