"""Built-in dashboard widgets. Each returns an API.md `Card`; they are computed in worker
threads by api/dashboard.py, so they may block briefly but must never raise for "normal"
situations (module not configured, nothing to show): they return a card saying so instead.

Labels follow the configured UI language (en / fr). Links are SPA routes
(/sessions/<id>, /tasks, /settings/<section>; the crons are /settings/crons).
"""
from __future__ import annotations

import copy
import datetime as dt
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import config

_T = {
    "fr": {
        "Server and usage": "Serveur et utilisation",
        "Credits": "Crédits",
        "Tokens today": "Tokens du jour",
        "Done this week": "Faites en 7 jours",
        "Error": "Erreur",
        "Workspace": "Espace de travail",
        "Activity": "Activité", "Running": "En cours", "Unread": "Non lues", "Today": "Aujourd'hui",
        "No session yet": "Aucune session pour l'instant", "Tasks": "Tâches", "Doing": "En cours",
        "Due today": "Pour aujourd'hui", "Overdue": "En retard", "Nothing due - well done": "Rien d'urgent, bravo",
        "Scheduled jobs": "Tâches planifiées", "Jobs": "Tâches", "Failed (24 h)": "Échecs (24 h)",
        "No run yet": "Aucune exécution", "Success": "Succès", "Failure": "Échec", "Server": "Serveur",
        "CPU": "CPU", "Memory": "Mémoire", "Disk": "Disque", "Memory backup": "Sauvegarde mémoire",
        "Not configured": "Non configuré", "Last backup": "Dernière sauvegarde", "Never": "Jamais",
        "Files": "Fichiers", "Telegram": "Telegram", "Bot": "Bot", "Status": "État", "Connected": "Connecté",
        "Stopped": "Arrêté", "Claude usage": "Utilisation Claude", "5-hour window": "Fenêtre 5 h",
        "7-day window": "Fenêtre 7 jours", "5-hour window: no limit on the Ultra plan": "Fenêtre 5 h : pas de limite avec le forfait Ultra", "Usage data unavailable": "Données d'utilisation indisponibles",
        "resets": "réinit.", "Set it up": "Configurer", "Load": "Charge",
        "Runs": "Exécutions", "Today's schedule": "Planning du jour",
        "Runs today": "Exécutions du jour", "Failed today": "Échecs du jour", "Next": "Prochaine",
        "Nothing scheduled today": "Rien de planifié aujourd'hui",
        "Sign Claude in on this server to read the plan usage.": "Connectez Claude sur ce serveur pour lire l'utilisation du forfait.",
        "Plan usage exists only for a Claude subscription (this server uses an API key).":
            "L'utilisation du forfait n'existe qu'avec un abonnement Claude (ce serveur utilise une clé API).",
        "Anthropic limits how often the usage can be read - next reading at": "Anthropic limite la fréquence de lecture - prochaine lecture à",
        "The Claude sign-in was refused: sign in again.": "La connexion Claude a été refusée : reconnectez-vous.",
        "Last known values - next reading at": "Dernières valeurs connues - prochaine lecture à",
        "Start your first session": "Démarrer votre première session",
        "Ask anything: a question, a task, an idea.": "Posez une question, confiez une tâche, notez une idée.",
        "No open task. Add one on the Tasks page, or just tell Harness \"remind me to...\".":
            "Aucune tâche ouverte. Ajoutez-en sur la page Tâches, ou dites simplement à Harness « rappelle-moi de… ».",
        "Nothing scheduled today.": "Rien de planifié aujourd'hui.",
        "Next run": "Prochaine exécution", "No active scheduled job.": "Aucune tâche planifiée active.",
        "Ask Harness to schedule one": "Demandez à Harness d'en programmer une",
        "Make it yours": "À votre image", "Take the tutorial": "Suivre le tutoriel",
        "4 short lessons, at your pace": "4 courtes leçons, à votre rythme",
        "Add a starter project": "Ajouter un projet de départ",
        "Online store, creator, freelance... ready to use": "Boutique, créateur, freelance… prêts à l'emploi",
        "Welcome! Everything starts with a session: Claude works in a topic, with its memory, on your server.":
            "Bienvenue ! Tout commence par une session : Harness travaille dans un topic, avec sa mémoire, sur votre serveur.", "today": "aujourd'hui", "tomorrow": "demain",
    },
    "es": {
        "Server and usage": "Servidor y uso",
        "Credits": "Créditos",
        "Tokens today": "Tokens de hoy",
        "Done this week": "Hechas en 7 días",
        "Error": "Error",
        "Workspace": "Espacio de trabajo",
        "Activity": "Actividad",
        "Running": "En curso",
        "Unread": "Sin leer",
        "Today": "Hoy",
        "No session yet": "Ninguna sesión por ahora",
        "Tasks": "Tareas",
        "Doing": "En curso",
        "Due today": "Para hoy",
        "Overdue": "Atrasadas",
        "Nothing due - well done": "Nada pendiente, ¡bien hecho!",
        "Scheduled jobs": "Tareas programadas",
        "Jobs": "Tareas",
        "Failed (24 h)": "Fallos (24 h)",
        "No run yet": "Ninguna ejecución",
        "Success": "Correcto",
        "Failure": "Fallo",
        "Server": "Servidor",
        "CPU": "CPU",
        "Memory": "Memoria",
        "Disk": "Disco",
        "Memory backup": "Copia de seguridad de la memoria",
        "Not configured": "Sin configurar",
        "Last backup": "Última copia",
        "Never": "Nunca",
        "Files": "Archivos",
        "Telegram": "Telegram",
        "Bot": "Bot",
        "Status": "Estado",
        "Connected": "Conectado",
        "Stopped": "Detenido",
        "Claude usage": "Uso de Claude",
        "5-hour window": "Ventana de 5 h",
        "7-day window": "Ventana de 7 días",
        "5-hour window: no limit on the Ultra plan": "Ventana de 5 h: sin límite con el plan Ultra",
        "Usage data unavailable": "Datos de uso no disponibles",
        "resets": "se reinicia",
        "Set it up": "Configurar",
        "Load": "Carga",
        "Runs": "Ejecuciones",
        "Today's schedule": 'Programación de hoy',
        "Runs today": "Ejecuciones de hoy",
        "Failed today": "Fallos de hoy",
        "Next": "Siguiente",
        "Nothing scheduled today": "Nada programado hoy",
        "Sign Claude in on this server to read the plan usage.": "Inicia sesión en Claude en este servidor para leer el uso del plan.",
        "Plan usage exists only for a Claude subscription (this server uses an API key).": "El uso del plan solo existe con una suscripción a Claude (este servidor usa una clave de API).",
        "Anthropic limits how often the usage can be read - next reading at": "Anthropic limita la frecuencia de lectura del uso: próxima lectura a las",
        "The Claude sign-in was refused: sign in again.": "Se ha rechazado el inicio de sesión de Claude: inicia sesión de nuevo.",
        "Last known values - next reading at": "Últimos valores conocidos: próxima lectura a las",
        "Start your first session": "Inicia tu primera sesión",
        "Ask anything: a question, a task, an idea.": "Pregunta lo que quieras: una duda, una tarea, una idea.",
        'No open task. Add one on the Tasks page, or just tell Harness "remind me to...".': 'Ninguna tarea abierta. Añade una en la página Tareas o dile a Harness «recuérdame que…».',
        "Nothing scheduled today.": "Nada programado hoy.",
        "Next run": "Próxima ejecución",
        "No active scheduled job.": "Ninguna tarea programada activa.",
        "Ask Harness to schedule one": "Pide a Harness que programe una",
        "Make it yours": "Hazlo tuyo",
        "Take the tutorial": "Hacer el tutorial",
        "4 short lessons, at your pace": "4 lecciones cortas, a tu ritmo",
        "Add a starter project": "Añadir un proyecto de inicio",
        "Online store, creator, freelance... ready to use": "Tienda online, creador, freelance… listos para usar",
        "Welcome! Everything starts with a session: Claude works in a topic, with its memory, on your server.": "¡Te damos la bienvenida! Todo empieza con una sesión: Claude trabaja en un tema, con su memoria, en tu servidor.",
        "today": "hoy",
        "tomorrow": "mañana",
    },
    "de": {
        "Server and usage": "Server und Nutzung",
        "Credits": "Guthaben",
        "Tokens today": "Tokens heute",
        "Done this week": "Erledigt in 7 Tagen",
        "Error": "Fehler",
        "Workspace": "Arbeitsbereich",
        "Activity": "Aktivität",
        "Running": "Läuft",
        "Unread": "Ungelesen",
        "Today": "Heute",
        "No session yet": "Noch keine Sitzung",
        "Tasks": "Aufgaben",
        "Doing": "In Arbeit",
        "Due today": "Heute fällig",
        "Overdue": "Überfällig",
        "Nothing due - well done": "Nichts fällig, gut gemacht",
        "Scheduled jobs": "Geplante Jobs",
        "Jobs": "Jobs",
        "Failed (24 h)": "Fehlgeschlagen (24 h)",
        "No run yet": "Noch kein Lauf",
        "Success": "Erfolg",
        "Failure": "Fehler",
        "Server": "Server",
        "CPU": "CPU",
        "Memory": "Arbeitsspeicher",
        "Disk": "Festplatte",
        "Memory backup": "Gedächtnis-Backup",
        "Not configured": "Nicht eingerichtet",
        "Last backup": "Letztes Backup",
        "Never": "Nie",
        "Files": "Dateien",
        "Telegram": "Telegram",
        "Bot": "Bot",
        "Status": "Status",
        "Connected": "Verbunden",
        "Stopped": "Gestoppt",
        "Claude usage": "Claude-Nutzung",
        "5-hour window": "5-Stunden-Fenster",
        "7-day window": "7-Tage-Fenster",
        "5-hour window: no limit on the Ultra plan": "5-Stunden-Fenster: kein Limit im Ultra-Tarif",
        "Usage data unavailable": "Nutzungsdaten nicht verfügbar",
        "resets": "Reset",
        "Set it up": "Einrichten",
        "Load": "Last",
        "Runs": "Läufe",
        "Today's schedule": 'Heutiger Zeitplan',
        "Runs today": "Läufe heute",
        "Failed today": "Heute fehlgeschlagen",
        "Next": "Nächster",
        "Nothing scheduled today": "Heute ist nichts geplant",
        "Sign Claude in on this server to read the plan usage.": "Melde Claude auf diesem Server an, um die Tarifnutzung zu lesen.",
        "Plan usage exists only for a Claude subscription (this server uses an API key).": "Die Tarifnutzung gibt es nur mit einem Claude-Abo (dieser Server nutzt einen API-Schlüssel).",
        "Anthropic limits how often the usage can be read - next reading at": "Anthropic begrenzt, wie oft die Nutzung gelesen werden kann - nächste Abfrage um",
        "The Claude sign-in was refused: sign in again.": "Die Claude-Anmeldung wurde abgelehnt: Melde dich erneut an.",
        "Last known values - next reading at": "Letzte bekannte Werte - nächste Abfrage um",
        "Start your first session": "Starte deine erste Sitzung",
        "Ask anything: a question, a task, an idea.": "Frag, was du willst: eine Frage, eine Aufgabe, eine Idee.",
        'No open task. Add one on the Tasks page, or just tell Harness "remind me to...".': 'Keine offene Aufgabe. Füge eine auf der Seite Aufgaben hinzu oder sag Harness einfach „erinnere mich an …“.',
        "Nothing scheduled today.": "Heute ist nichts geplant.",
        "Next run": "Nächster Lauf",
        "No active scheduled job.": "Kein aktiver geplanter Job.",
        "Ask Harness to schedule one": "Bitte Harness, einen zu planen",
        "Make it yours": "Mach es zu deinem",
        "Take the tutorial": "Tutorial machen",
        "4 short lessons, at your pace": "4 kurze Lektionen, in deinem Tempo",
        "Add a starter project": "Startprojekt hinzufügen",
        "Online store, creator, freelance... ready to use": "Onlineshop, Creator, Freelancer … sofort einsatzbereit",
        "Welcome! Everything starts with a session: Claude works in a topic, with its memory, on your server.": "Willkommen! Alles beginnt mit einer Sitzung: Claude arbeitet in einem Thema, mit seinem Gedächtnis, auf deinem Server.",
        "today": "heute",
        "tomorrow": "morgen",
    },
    "it": {
        "Server and usage": "Server e utilizzo",
        "Credits": "Crediti",
        "Tokens today": "Token di oggi",
        "Done this week": "Fatte in 7 giorni",
        "Error": "Errore",
        "Workspace": "Spazio di lavoro",
        "Activity": "Attività recente",
        "Running": "In corso",
        "Unread": "Da leggere",
        "Today": "Oggi",
        "No session yet": "Ancora nessuna sessione",
        "Tasks": "Attività",
        "Doing": "In corso",
        "Due today": "In scadenza oggi",
        "Overdue": "In ritardo",
        "Nothing due - well done": "Niente in scadenza, ottimo lavoro",
        "Scheduled jobs": "Job pianificati",
        "Jobs": "Job",
        "Failed (24 h)": "Falliti (24 h)",
        "No run yet": "Ancora nessuna esecuzione",
        "Success": "Riuscito",
        "Failure": "Fallito",
        "Server": "Server",
        "CPU": "CPU",
        "Memory": "Memoria",
        "Disk": "Disco",
        "Memory backup": "Backup della memoria",
        "Not configured": "Non configurato",
        "Last backup": "Ultimo backup",
        "Never": "Mai",
        "Files": "File",
        "Telegram": "Telegram",
        "Bot": "Bot",
        "Status": "Stato",
        "Connected": "Connesso",
        "Stopped": "Fermo",
        "Claude usage": "Utilizzo di Claude",
        "5-hour window": "Finestra di 5 h",
        "7-day window": "Finestra di 7 giorni",
        "5-hour window: no limit on the Ultra plan": "Finestra di 5 h: nessun limite con il piano Ultra",
        "Usage data unavailable": "Dati di utilizzo non disponibili",
        "resets": "si azzera",
        "Set it up": "Configura",
        "Load": "Carico",
        "Runs": "Esecuzioni",
        "Today's schedule": "Programma di oggi",
        "Runs today": "Esecuzioni di oggi",
        "Failed today": "Falliti oggi",
        "Next": "Prossimo",
        "Nothing scheduled today": "Niente di pianificato oggi",
        "Sign Claude in on this server to read the plan usage.": "Accedi a Claude su questo server per leggere l'utilizzo del piano.",
        "Plan usage exists only for a Claude subscription (this server uses an API key).": "L'utilizzo del piano esiste solo con un abbonamento Claude (questo server usa una chiave API).",
        "Anthropic limits how often the usage can be read - next reading at": "Anthropic limita la frequenza di lettura dell'utilizzo - prossima lettura alle",
        "The Claude sign-in was refused: sign in again.": "L'accesso a Claude è stato rifiutato: accedi di nuovo.",
        "Last known values - next reading at": "Ultimi valori noti - prossima lettura alle",
        "Start your first session": "Avvia la tua prima sessione",
        "Ask anything: a question, a task, an idea.": "Chiedi quello che vuoi: una domanda, un compito, un'idea.",
        'No open task. Add one on the Tasks page, or just tell Harness "remind me to...".': 'Nessuna attività aperta. Aggiungine una nella pagina Attività, o di\' semplicemente a Harness "ricordami di…".',
        "Nothing scheduled today.": "Niente di pianificato oggi.",
        "Next run": "Prossima esecuzione",
        "No active scheduled job.": "Nessun job pianificato attivo.",
        "Ask Harness to schedule one": "Chiedi a Harness di pianificarne uno",
        "Make it yours": "Rendilo tuo",
        "Take the tutorial": "Segui il tutorial",
        "4 short lessons, at your pace": "4 brevi lezioni, al tuo ritmo",
        "Add a starter project": "Aggiungi un progetto iniziale",
        "Online store, creator, freelance... ready to use": "Negozio online, creator, freelance… pronti all'uso",
        "Welcome! Everything starts with a session: Claude works in a topic, with its memory, on your server.": "Benvenuto! Tutto parte da una sessione: Claude lavora in un argomento, con la sua memoria, sul tuo server.",
        "today": "oggi",
        "tomorrow": "domani",
    },
    "pt": {
        "Server and usage": "Servidor e uso",
        "Credits": "Créditos",
        "Tokens today": "Tokens de hoje",
        "Done this week": "Feitas em 7 dias",
        "Error": "Erro",
        "Workspace": "Espaço de trabalho",
        "Activity": "Atividade",
        "Running": "Em andamento",
        "Unread": "Não lidas",
        "Today": "Hoje",
        "No session yet": "Nenhuma sessão ainda",
        "Tasks": "Tarefas",
        "Doing": "Em andamento",
        "Due today": "Para hoje",
        "Overdue": "Atrasadas",
        "Nothing due - well done": "Nada pendente, muito bem",
        "Scheduled jobs": "Tarefas agendadas",
        "Jobs": "Tarefas",
        "Failed (24 h)": "Falhas (24 h)",
        "No run yet": "Nenhuma execução ainda",
        "Success": "Sucesso",
        "Failure": "Falha",
        "Server": "Servidor",
        "CPU": "CPU",
        "Memory": "Memória",
        "Disk": "Disco",
        "Memory backup": "Backup da memória",
        "Not configured": "Não configurado",
        "Last backup": "Último backup",
        "Never": "Nunca",
        "Files": "Arquivos",
        "Telegram": "Telegram",
        "Bot": "Bot",
        "Status": "Status",
        "Connected": "Conectado",
        "Stopped": "Parado",
        "Claude usage": "Uso do Claude",
        "5-hour window": "Janela de 5 h",
        "7-day window": "Janela de 7 dias",
        "5-hour window: no limit on the Ultra plan": "Janela de 5 h: sem limite no plano Ultra",
        "Usage data unavailable": "Dados de uso indisponíveis",
        "resets": "reinicia",
        "Set it up": "Configurar",
        "Load": "Carga",
        "Runs": "Execuções",
        "Today's schedule": "Agenda de hoje",
        "Runs today": "Execuções de hoje",
        "Failed today": "Falhas de hoje",
        "Next": "Próxima",
        "Nothing scheduled today": "Nada agendado hoje",
        "Sign Claude in on this server to read the plan usage.": "Conecte o Claude neste servidor para ver o uso do plano.",
        "Plan usage exists only for a Claude subscription (this server uses an API key).": "O uso do plano só existe com uma assinatura do Claude (este servidor usa uma chave de API).",
        "Anthropic limits how often the usage can be read - next reading at": "A Anthropic limita a frequência de leitura do uso - próxima leitura às",
        "The Claude sign-in was refused: sign in again.": "O login do Claude foi recusado: entre novamente.",
        "Last known values - next reading at": "Últimos valores conhecidos - próxima leitura às",
        "Start your first session": "Comece sua primeira sessão",
        "Ask anything: a question, a task, an idea.": "Peça o que quiser: uma pergunta, uma tarefa, uma ideia.",
        'No open task. Add one on the Tasks page, or just tell Harness "remind me to...".': 'Nenhuma tarefa aberta. Adicione uma na página Tarefas ou simplesmente diga ao Harness "me lembre de…".',
        "Nothing scheduled today.": "Nada agendado hoje.",
        "Next run": "Próxima execução",
        "No active scheduled job.": "Nenhuma tarefa agendada ativa.",
        "Ask Harness to schedule one": "Peça ao Harness para agendar uma",
        "Make it yours": "Deixe do seu jeito",
        "Take the tutorial": "Fazer o tutorial",
        "4 short lessons, at your pace": "4 lições curtas, no seu ritmo",
        "Add a starter project": "Adicionar um projeto inicial",
        "Online store, creator, freelance... ready to use": "Loja online, criador, freelancer… prontos para usar",
        "Welcome! Everything starts with a session: Claude works in a topic, with its memory, on your server.": "Boas-vindas! Tudo começa com uma sessão: o Claude trabalha em um tópico, com sua memória, no seu servidor.",
        "today": "hoje",
        "tomorrow": "amanhã",
    },
    "zh": {
        "Server and usage": "服务器与用量",
        "Credits": "额度",
        "Tokens today": "今日令牌",
        "Done this week": "7 天内完成",
        "Error": "错误",
        "Workspace": "工作区",
        "Activity": "活动",
        "Running": "运行中",
        "Unread": "未读",
        "Today": "今天",
        "No session yet": "暂无会话",
        "Tasks": "任务",
        "Doing": "进行中",
        "Due today": "今天到期",
        "Overdue": "已逾期",
        "Nothing due - well done": "没有到期的任务，干得好",
        "Scheduled jobs": "定时任务",
        "Jobs": "任务",
        "Failed (24 h)": "失败（24 小时）",
        "No run yet": "尚未运行",
        "Success": "成功",
        "Failure": "失败",
        "Server": "服务器",
        "CPU": "CPU",
        "Memory": "内存",
        "Disk": "磁盘",
        "Memory backup": "记忆备份",
        "Not configured": "未配置",
        "Last backup": "上次备份",
        "Never": "从未",
        "Files": "文件",
        "Telegram": "Telegram",
        "Bot": "机器人",
        "Status": "状态",
        "Connected": "已连接",
        "Stopped": "已停止",
        "Claude usage": "Claude 用量",
        "5-hour window": "5 小时窗口",
        "7-day window": "7 天窗口",
        "5-hour window: no limit on the Ultra plan": "5 小时窗口：Ultra 套餐无限制",
        "Usage data unavailable": "用量数据不可用",
        "resets": "重置",
        "Set it up": "去设置",
        "Load": "负载",
        "Runs": "运行次数",
        "Today's schedule": '今日日程',
        "Runs today": "今日运行",
        "Failed today": "今日失败",
        "Next": "下一个",
        "Nothing scheduled today": "今天没有安排",
        "Sign Claude in on this server to read the plan usage.": "请在此服务器上登录 Claude 以读取套餐用量。",
        "Plan usage exists only for a Claude subscription (this server uses an API key).": "只有 Claude 订阅才有套餐用量（此服务器使用的是 API 密钥）。",
        "Anthropic limits how often the usage can be read - next reading at": "Anthropic 限制了用量的读取频率 - 下次读取时间",
        "The Claude sign-in was refused: sign in again.": "Claude 登录被拒绝：请重新登录。",
        "Last known values - next reading at": "最近一次已知数值 - 下次读取时间",
        "Start your first session": "开始你的第一个会话",
        "Ask anything: a question, a task, an idea.": "什么都可以问：一个问题、一项任务、一个想法。",
        'No open task. Add one on the Tasks page, or just tell Harness "remind me to...".': '没有未完成的任务。在任务页面添加一个，或者直接对 Harness 说“提醒我……”。',
        "Nothing scheduled today.": "今天没有安排。",
        "Next run": "下次运行",
        "No active scheduled job.": "没有启用的定时任务。",
        "Ask Harness to schedule one": "让 Harness 安排一个",
        "Make it yours": "打造你自己的仪表盘",
        "Take the tutorial": "学习教程",
        "4 short lessons, at your pace": "4 节短课，按你的节奏来",
        "Add a starter project": "添加入门项目",
        "Online store, creator, freelance... ready to use": "网店、创作者、自由职业……开箱即用",
        "Welcome! Everything starts with a session: Claude works in a topic, with its memory, on your server.": "欢迎！一切从会话开始：Claude 在你的服务器上、在一个主题中带着它的记忆工作。",
        "today": "今天",
        "tomorrow": "明天",
    },
    "ja": {
        "Server and usage": "サーバーと使用量",
        "Credits": "クレジット",
        "Tokens today": "今日のトークン",
        "Done this week": "7 日間で完了",
        "Error": "エラー",
        "Workspace": "ワークスペース",
        "Activity": "アクティビティ",
        "Running": "実行中",
        "Unread": "未読",
        "Today": "今日",
        "No session yet": "セッションはまだありません",
        "Tasks": "タスク",
        "Doing": "進行中",
        "Due today": "今日が期限",
        "Overdue": "期限切れ",
        "Nothing due - well done": "期限のタスクはありません。お見事です",
        "Scheduled jobs": "定期ジョブ",
        "Jobs": "ジョブ",
        "Failed (24 h)": "失敗（24 時間）",
        "No run yet": "実行はまだありません",
        "Success": "成功",
        "Failure": "失敗",
        "Server": "サーバー",
        "CPU": "CPU",
        "Memory": "メモリ",
        "Disk": "ディスク",
        "Memory backup": "メモリのバックアップ",
        "Not configured": "未設定",
        "Last backup": "前回のバックアップ",
        "Never": "なし",
        "Files": "ファイル",
        "Telegram": "Telegram",
        "Bot": "ボット",
        "Status": "状態",
        "Connected": "接続済み",
        "Stopped": "停止中",
        "Claude usage": "Claude の使用量",
        "5-hour window": "5 時間枠",
        "7-day window": "7 日間枠",
        "5-hour window: no limit on the Ultra plan": "5 時間枠：Ultra プランでは制限なし",
        "Usage data unavailable": "使用量データを取得できません",
        "resets": "リセット",
        "Set it up": "設定する",
        "Load": "負荷",
        "Runs": "実行",
        "Today's schedule": '今日のスケジュール',
        "Runs today": "今日の実行",
        "Failed today": "今日の失敗",
        "Next": "次回",
        "Nothing scheduled today": "今日の予定はありません",
        "Sign Claude in on this server to read the plan usage.": "プランの使用量を読み取るには、このサーバーで Claude にサインインしてください。",
        "Plan usage exists only for a Claude subscription (this server uses an API key).": "プランの使用量は Claude のサブスクリプションでのみ表示されます（このサーバーは API キーを使用しています）。",
        "Anthropic limits how often the usage can be read - next reading at": "Anthropic は使用量の読み取り頻度を制限しています - 次回の読み取り",
        "The Claude sign-in was refused: sign in again.": "Claude のサインインが拒否されました。もう一度サインインしてください。",
        "Last known values - next reading at": "最後に取得した値 - 次回の読み取り",
        "Start your first session": "最初のセッションを始める",
        "Ask anything: a question, a task, an idea.": "質問、タスク、アイデアなど、何でも聞いてください。",
        'No open task. Add one on the Tasks page, or just tell Harness "remind me to...".': '未完了のタスクはありません。タスクページで追加するか、Harness に「…をリマインドして」と伝えてください。',
        "Nothing scheduled today.": "今日の予定はありません。",
        "Next run": "次回の実行",
        "No active scheduled job.": "有効な定期ジョブはありません。",
        "Ask Harness to schedule one": "Harness にスケジュールを頼む",
        "Make it yours": "自分仕様にする",
        "Take the tutorial": "チュートリアルを受ける",
        "4 short lessons, at your pace": "短いレッスン 4 つ、自分のペースで",
        "Add a starter project": "スタータープロジェクトを追加",
        "Online store, creator, freelance... ready to use": "オンラインストア、クリエイター、フリーランス…すぐに使えます",
        "Welcome! Everything starts with a session: Claude works in a topic, with its memory, on your server.": "ようこそ！すべてはセッションから始まります。Claude はあなたのサーバー上で、トピックの中で、メモリを持って作業します。",
        "today": "今日",
        "tomorrow": "明日",
    },
}


def t(text: str) -> str:
    return _T.get(config.language(), {}).get(text, text)


# What is built around a value, where the word order or the unit depends on the language.
_FORMS = {
    "en": {"ago": "{v} ago", "day": "d", "up": "Up {v}", "more": "+{n} more jobs", "available": "{v} available",
           "free": "{v} free", "days": None},
    "fr": {"ago": "il y a {v}", "day": "j", "up": "Allumé depuis {v}", "more": "+{n} autres tâches",
           "available": "{v} disponibles", "free": "{v} libres",
           "days": ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]},
    "es": {"ago": "hace {v}", "day": "d", "up": "Encendido desde hace {v}", "more": "+{n} tareas más",
           "available": "{v} disponibles", "free": "{v} libres",
           "days": ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]},
    "de": {"ago": "vor {v}", "day": "T", "up": "Läuft seit {v}", "more": "+{n} weitere Jobs",
           "available": "{v} verfügbar", "free": "{v} frei",
           "days": ["Mo.", "Di.", "Mi.", "Do.", "Fr.", "Sa.", "So."]},
    "it": {"ago": "{v} fa", "day": "g", "up": "Acceso da {v}", "more": "+{n} altri job",
           "available": "{v} disponibili", "free": "{v} liberi",
           "days": ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]},
    "pt": {"ago": "há {v}", "day": "d", "up": "Ligado há {v}", "more": "+{n} outras tarefas",
           "available": "{v} disponíveis", "free": "{v} livres",
           "days": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]},
    "zh": {"ago": "{v}前", "day": "天", "up": "已运行 {v}", "more": "另有 {n} 个任务", "available": "可用 {v}",
           "free": "剩余 {v}", "days": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]},
    "ja": {"ago": "{v}前", "day": "日", "up": "稼働時間 {v}", "more": "他 {n} 件のジョブ", "available": "空き {v}",
           "free": "空き {v}", "days": ["月", "火", "水", "木", "金", "土", "日"]},
}


def _form(key: str, **kw: Any) -> Any:
    v = _FORMS.get(config.language(), _FORMS["en"])[key]
    return v.format(**kw) if kw else v


def _zone() -> ZoneInfo:
    try:
        return ZoneInfo(config.load_config().get("timezone") or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def ago(ts: float | None) -> str:
    if not ts:
        return t("Never")
    s = max(0, time.time() - float(ts))
    if s < 60:
        v = f"{int(s)} s"
    elif s < 3600:
        v = f"{int(s // 60)} min"
    elif s < 86400:
        v = f"{int(s // 3600)} h"
    else:
        v = f"{int(s // 86400)} {_form('day')}"
    return _form("ago", v=v)


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n < 1e12 else f"{n / 1e12:.2f} TB"


# ---- widgets --------------------------------------------------------------------------------
def _where(path: str) -> tuple[str, list[str]]:
    """The project of a session folder and its short path: projects/acme/topics/blog -> ("acme", ["acme", "blog"])."""
    parts = [p for p in (path or "").split("/") if p]
    if len(parts) >= 2 and parts[0] == "projects":
        rest = [p for i, p in enumerate(parts[2:]) if not (i % 2 == 0 and p in ("topics", "agents"))]
        return parts[1], [parts[1], *rest][:3]
    return "", [t("Workspace"), *parts][:3]


def _avatars() -> Callable[[str], dict | None]:
    """The chip of a workspace project (its emoji and colour), read once per project."""
    from . import workspace
    seen: dict[str, dict | None] = {}

    def get(project: str) -> dict | None:
        if not project:
            return None
        if project not in seen:
            try:
                seen[project] = {"emoji": workspace.project_emoji(project), "text": project,
                                 "color": workspace.project_color(project)}
            except Exception:  # noqa: BLE001 - a bad .meta must not break the dashboard
                seen[project] = {"text": project}
        return seen[project]
    return get


def _token_days(n: int = 14) -> list[int]:
    """Tokens per day over the last n days (oldest first), from Settings -> Usage's cached payload."""
    from . import stats
    try:
        days = {d["date"]: int(d.get("tokens") or 0) for d in stats.tokens().get("days", [])}
    except Exception:  # noqa: BLE001
        return []
    today = dt.datetime.now(_zone()).date()
    return [days.get((today - dt.timedelta(days=i)).isoformat(), 0) for i in range(n - 1, -1, -1)]


def activity(force: bool = False) -> dict:
    from . import jarvis
    from .sessions import service                       # owned by core
    # Jarvis's own sessions are hidden from the owner (never opened, never read): not counted either
    sessions = [s for s in service.list_sessions() if not s.get("archived") and not jarvis.hides(s.get("path"))]
    if not sessions:
        return {"title": t("Activity"), "link": "/sessions", "blocks": _first_steps()}
    midnight = dt.datetime.now(_zone()).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    running = [s for s in sessions if s.get("state") == "running"]
    unread = [s for s in sessions if s.get("unread")]
    today = [s for s in sessions if (s.get("updated") or 0) >= midnight]
    # the running ones first, then the latest
    recent = sorted(sessions, key=lambda s: (s.get("state") == "running", s.get("updated") or 0), reverse=True)[:5]
    avatar = _avatars()
    items = []
    for s in recent:
        project, crumbs = _where(s.get("path") or "")
        it: dict[str, Any] = {"title": s.get("title") or "Untitled", "crumbs": crumbs, "avatar": avatar(project),
                              "href": f"/sessions/{s['id']}", "status": "ok" if s.get("unread") else None}
        if s.get("state") == "running":
            it["badge"] = {"text": t("Running"), "live": True}
        elif s.get("state") == "error":
            it["badge"] = {"text": t("Error"), "tone": "error"}
        else:
            it["value"] = ago(s.get("updated"))
        items.append(it)
    tokens = _token_days()
    stats = [
        {"type": "stat", "label": t("Running"), "value": len(running), "icon": "loader", "live": bool(running)},
        {"type": "stat", "label": t("Unread"), "value": len(unread), "icon": "bell-dot", "tone": "ok" if unread else None},
        {"type": "stat", "label": t("Today"), "value": len(today), "icon": "calendar-days"}]
    if tokens and any(tokens):
        stats.append({"type": "stat", "label": t("Tokens today"), "value": tokens[-1], "icon": "zap", "spark": tokens})
    return {"title": t("Activity"), "link": "/sessions", "blocks": [
        {"type": "stats", "items": stats},
        {"type": "list", "items": items, "empty": t("No session yet")}]}


def _first_steps() -> list[dict]:
    """No session yet: where to start."""
    ws = config.workspace()
    inbox = "projects/general/topics/inbox"
    tutorial = next((p for p in ("projects/system/topics/tutorial", "projects/tutorial/topics/1-first-steps")
                     if (ws / p).is_dir()), None)
    items = [{"icon": "message-square", "title": t("Start your first session"),
              "subtitle": t("Ask anything: a question, a task, an idea."),
              "href": f"/sessions?path={inbox}&new=1" if (ws / inbox).is_dir() else "/sessions"}]
    if tutorial:
        items.append({"icon": "graduation-cap", "title": t("Take the tutorial"), "subtitle": t("4 short lessons, at your pace"),
                      "href": f"/sessions?path={tutorial}&new=1"})
    items.append({"icon": "folder-plus", "title": t("Add a starter project"),
                  "subtitle": t("Online store, creator, freelance... ready to use"), "href": "/settings/templates"})
    return [{"type": "markdown", "text": t("Welcome! Everything starts with a session: Claude works in a topic, "
                                           "with its memory, on your server.")},
            {"type": "list", "grid": True, "items": items}]


def _due_text(due: str) -> str:
    try:
        d = dt.date.fromisoformat(due)
    except ValueError:
        return due
    return f"{d:%b} {d.day}" if config.language() == "en" else f"{d:%d/%m}"


def tasks(force: bool = False) -> dict:
    from .api import tasks as tasks_api
    s = tasks_api.summary()
    if "error" in s:
        return {"title": t("Tasks"), "status": "error", "link": "/tasks",
                "blocks": [{"type": "markdown", "text": s["error"]}]}
    done = s.get("done_days") or []
    week = sum(done)
    ring = {"type": "rings", "items": [{"label": t("Done this week"), "value": week, "max": max(1, week + s["open"]),
                                       "tone": "ok", "spark": done}]}
    if not s["open"]:
        return {"title": t("Tasks"), "link": "/tasks", "blocks": [*([ring] if week else []), {"type": "markdown", "text": t(
            "No open task. Add one on the Tasks page, or just tell Harness \"remind me to...\".")}]}
    projects = s.get("projects") or {}
    items = []
    for task in s["items"][:6]:
        due = task.get("due")
        proj = projects.get(task.get("project_id") or "") or {}
        if due and due < s["today"]:
            badge = {"text": _due_text(due), "tone": "error"}
        elif due == s["today"]:
            badge = {"text": t("Today"), "tone": "warn"}
        elif due:
            badge = {"text": _due_text(due)}
        else:
            badge = {"text": t("Doing"), "live": True}
        items.append({"title": task["title"], "href": f"/tasks?task={task['id']}", "badge": badge,
                      "crumbs": [proj["name"]] if proj.get("name") else None, "level": task.get("priority") or 0,
                      "avatar": {"text": proj.get("name") or task["title"], "color": proj.get("color")}})
    return {"title": t("Tasks"), "link": "/tasks", "status": "warn" if s["overdue"] else "ok", "blocks": [
        ring,
        {"type": "stats", "items": [
            {"type": "stat", "label": t("Doing"), "value": s["doing"], "icon": "play"},
            {"type": "stat", "label": t("Due today"), "value": s["due_today"], "icon": "calendar-clock",
             "tone": "warn" if s["due_today"] else None},
            {"type": "stat", "label": t("Overdue"), "value": s["overdue"], "icon": "alarm-clock",
             "tone": "error" if s["overdue"] else None}]},
        {"type": "list", "items": items, "empty": t("Nothing due - well done")}]}


def crons(force: bool = False) -> dict:
    from . import crons as cr
    jobs = cr.list_jobs()
    runs = cr.read_runs(limit=500)
    now, zone = time.time(), _zone()
    failed_24h = [r for r in runs if not r.get("ok") and now - (r.get("at") or 0) < 86400]
    # runs per day, last 14 days (ok / failed)
    today = dt.datetime.now(zone).date()
    days = [today - dt.timedelta(days=i) for i in range(13, -1, -1)]
    ok_pts = {d: 0 for d in days}
    ko_pts = {d: 0 for d in days}
    for r in runs:
        d = dt.datetime.fromtimestamp(r.get("at") or 0, zone).date()
        if d in ok_pts:
            (ok_pts if r.get("ok") else ko_pts)[d] += 1
    items = [{"title": r.get("name") or r.get("cron_id"), "subtitle": ago(r.get("at")),
              "value": cr.fmt_duration(r.get("duration_s")), "status": "ok" if r.get("ok") else "error",
              "href": f"/settings/crons?job={r.get('cron_id')}"} for r in runs[:5]]
    blocks: list[dict] = [
        {"type": "stats", "items": [
            {"type": "stat", "label": t("Jobs"), "value": sum(1 for j in jobs if j["enabled"])},
            {"type": "stat", "label": t("Failed (24 h)"), "value": len(failed_24h),
             "tone": "error" if failed_24h else None}]},
        {"type": "list", "items": items, "empty": t("No run yet")}]
    if runs:
        blocks.append({"type": "chart", "kind": "bar", "series": [
            {"name": t("Success"), "points": [[d.isoformat(), ok_pts[d]] for d in days]},
            {"name": t("Failure"), "points": [[d.isoformat(), ko_pts[d]] for d in days]}]})
    return {"title": t("Scheduled jobs"), "link": "/settings/crons", "status": "error" if failed_24h else "ok",
            "blocks": blocks}


LANE_COLORS = ["#3b82f6", "#22d3ee", "#34d399", "#fbbf24", "#a78bfa", "#f472b6", "#fb923c", "#60a5fa"]
MAX_LANES, MAX_PLANNED = 8, 144  # 144 = every 10 min: still one bar per run; denser = a band


def day(force: bool = False) -> dict:
    """Today's schedule: one lane per job on a 00:00-24:00 axis - past runs (ok / failed),
    the running one, the runs still planned today, and "now"."""
    from . import crons as cr
    zone = _zone()
    now = time.time()
    today = dt.datetime.fromtimestamp(now, zone).date()
    start = dt.datetime(today.year, today.month, today.day, tzinfo=zone).timestamp()
    tomorrow = today + dt.timedelta(days=1)                # a DST day lasts 23 or 25 h, not 86400 s
    end = dt.datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=zone).timestamp()
    runs = [r for r in cr.read_runs(limit=2000) if start <= (r.get("at") or 0) < end]
    by_job: dict[str, list[dict]] = {}
    for r in runs:
        by_job.setdefault(str(r.get("cron_id")), []).append(r)
    lanes, nxt = [], None
    for j in cr.list_jobs():
        past = by_job.get(j["id"], [])
        if not j.get("enabled") and not past:
            continue
        ev = [{"at": r["at"], "state": "ok" if r.get("ok") else "error",
               "label": f"{dt.datetime.fromtimestamp(r['at'], zone):%H:%M} · {cr.fmt_duration(r.get('duration_s'))}"}
              for r in past]
        if cr.is_running(j["id"]):
            ev.append({"at": now, "state": "running", "label": t("Running")})
        planned: list[float] = []
        if j.get("enabled"):
            try:
                for at in cr.job_runs(j, after=now, zone=zone):
                    if at >= end or len(planned) > MAX_PLANNED:
                        break
                    planned.append(at)
            except Exception:  # noqa: BLE001 - a bad expression must not break the dashboard
                planned = []
        dense = len(planned) > MAX_PLANNED or len(ev) > MAX_PLANNED
        if not dense:
            ev += [{"at": at, "state": "planned", "label": f"{dt.datetime.fromtimestamp(at, zone):%H:%M}"} for at in planned]
        if planned and (nxt is None or planned[0] < nxt[0]):
            nxt = (planned[0], j.get("name") or j["id"])
        if not ev and not dense:
            continue
        lanes.append({"name": j.get("name") or j["id"], "sub": j.get("human") or cr.humanize(j["schedule"]), "dense": dense,
                      "kind": j.get("kind"), "events": ev if not dense else ev[:MAX_PLANNED],
                      "first": min([e["at"] for e in ev] + planned[:1] or [end]), "href": f"/settings/crons?job={j['id']}"})
    lanes.sort(key=lambda l: l["first"])
    extra = max(0, len(lanes) - MAX_LANES)
    lanes = lanes[:MAX_LANES]
    for i, lane in enumerate(lanes):
        lane["color"] = LANE_COLORS[i % len(LANE_COLORS)]
        lane.pop("first", None)
    failed = sum(1 for r in runs if not r.get("ok"))
    stats = [{"type": "stat", "label": t("Runs today"), "value": len(runs)},
             {"type": "stat", "label": t("Failed today"), "value": failed, "tone": "error" if failed else None}]
    if nxt:
        stats.append({"type": "stat", "label": t("Next"), "value": f"{dt.datetime.fromtimestamp(nxt[0], zone):%H:%M}",
                      "hint": nxt[1]})
    if not lanes and not runs:
        return {"title": t("Today's schedule"), "link": "/settings/crons", "blocks": _next_run_blocks(cr, zone, now, start)}
    blocks: list[dict] = [{"type": "stats", "items": stats}]
    if lanes:
        blocks.append({"type": "timeline", "start": start, "end": end, "now": now, "lanes": lanes,
                       "more": _form("more", n=extra) if extra else None})
    else:
        blocks.append({"type": "markdown", "text": t("Nothing scheduled today")})
    return {"title": t("Today's schedule"), "link": "/settings/crons", "status": "error" if failed else "ok", "blocks": blocks}


def _next_run_blocks(cr: Any, zone: ZoneInfo, now: float, start: float) -> list[dict]:
    """Empty day: say so, and when the next job runs (or how to get one)."""
    nxt = None
    for j in cr.list_jobs():
        if not j.get("enabled"):
            continue
        try:
            at = next(iter(cr.job_runs(j, after=now, zone=zone)), None)
        except Exception:  # noqa: BLE001
            at = None
        if at and at < now + 8 * 86400 and (nxt is None or at < nxt[0]):
            nxt = (at, j.get("name") or j["id"], j["id"])
    if not nxt:
        from .cmd_core import update_topic
        ask = f"/sessions?path=projects/{update_topic().replace('/', '/topics/', 1)}&new=1"
        return [{"type": "markdown", "text": f"{t('Nothing scheduled today.')} {t('No active scheduled job.')}"},
                {"type": "list", "items": [{"title": t("Ask Harness to schedule one"), "href": ask}]}]
    when = dt.datetime.fromtimestamp(nxt[0], zone)
    days = (when.date() - dt.datetime.fromtimestamp(start, zone).date()).days
    day_label = t("today") if days == 0 else t("tomorrow") if days == 1 else \
        _form("days")[when.weekday()] if _form("days") else when.strftime("%a")
    return [{"type": "markdown", "text": t("Nothing scheduled today.")},
            {"type": "list", "items": [{"title": nxt[1], "subtitle": t("Next run"),
                                        "value": f"{day_label} {when:%H:%M}", "href": f"/settings/crons?job={nxt[2]}"}]}]


def _window_label(minutes: int | None) -> str:
    if minutes == 300:
        return t("5-hour window")
    if minutes == 10080:
        return t("7-day window")
    if minutes and minutes % 1440 == 0:
        return f"{minutes // 1440} {_form('day')}"
    return f"{round(minutes / 60)} h" if minutes else "?"


def _usage_blocks(force: bool) -> list[dict]:
    """The active engine's usage: its plan's windows as rings (Claude: the limits seen in turns, or the usage endpoint
    with Settings -> Usage on; Codex on a ChatGPT plan: the windows its turns print), or the credits of an OpenRouter
    key. Nothing when the engine has no quota to read (an API key) or none was seen yet."""
    from . import health, providers
    try:
        eu = health.engine_usage()
    except Exception:  # noqa: BLE001 - an engine that cannot be read must not break the card
        return []
    kind = (providers.get(eu["provider"]) or {}).get("quota") or ""
    title = eu["label"]
    wins: list[dict] = []
    notes: list[str] = []
    if kind == "claude":
        u = health.usage(force)
        if u.get("plan"):
            title = f"{title} · {u['plan']}"
        if u.get("available"):
            wins = [{"minutes": m, **u[k]} for k, m in (("five_hour", 300), ("seven_day", 10080))
                    if u.get(k) and u[k].get("pct") is not None]
            if u.get("five_hour") is None and u.get("plan") == "Ultra":
                notes.append(t("5-hour window: no limit on the Ultra plan"))
            if u.get("stale") and u.get("retry_at"):
                notes.append(f"{t('Last known values - next reading at')} {_clock(u['retry_at'])}")
        elif u.get("reason") not in (None, "disabled"):
            notes.append(_usage_reason(u))
    elif kind == "chatgpt":
        from .engines import codex
        lim = codex.limits()
        if lim:
            wins = lim["windows"]
            if lim.get("plan"):
                title = f"{title} · {lim['plan'].capitalize()}"
    q = eu.get("quota")
    rings = [{"label": _window_label(w.get("minutes")), "value": w["pct"], "max": 100, "format": "percent",
              "tone": "error" if w["pct"] >= 95 else "warn" if w["pct"] >= 80 else None,
              "hint": f"{t('resets')} {_reset(w['resets_at'])}" if w.get("resets_at") else None} for w in wins]
    if not rings and isinstance(q, dict) and q.get("limit"):
        used, limit = float(q.get("used") or 0), float(q["limit"])
        pct = used / limit * 100 if limit else 0
        rings = [{"label": t("Credits"), "value": round(used, 2), "max": round(limit, 2), "format": "fraction", "unit": "$",
                  "tone": "error" if pct >= 95 else "warn" if pct >= 80 else None}]
    if not rings and not notes:
        return []
    return ([{"type": "rings", "title": title, "icon": "gauge", "items": rings}] if rings else []) + \
        [{"type": "markdown", "text": n} for n in notes]


def server(force: bool = False) -> dict:
    """The server (CPU, memory, disk as bars, uptime, issues) and the active engine's usage (rings) in one card."""
    from . import health
    h = health.collect(force)
    mem, dsk = h["mem"], h["disk"]
    used = mem["total"] - mem["avail"]
    up_d = h["uptime_s"] / 86400
    levels = {i["level"] for i in h["issues"]}
    try:
        usage = _usage_blocks(force)
    except Exception:  # noqa: BLE001 - an unreadable usage must not take CPU, memory and disk down with it
        usage = []
    worst = max((r["value"] / r["max"] * 100 for b in usage if b["type"] == "rings" for r in b["items"] if r["max"]),
                default=0)
    status = "error" if "error" in levels or worst >= 95 else "warn" if levels or worst >= 80 else "ok"
    return {"title": t("Server and usage") if usage else t("Server"), "link": "/settings/system", "status": status,
            "blocks": [
                *usage,
                {"type": "progress", "label": t("CPU"), "value": h["cpu_pct"] or 0, "max": 100, "format": "percent",
                 "hint": f"{t('Load')} {' / '.join(f'{x:.2f}' for x in h['load'])}"},
                {"type": "progress", "label": t("Memory"), "value": round(used / 1e9, 1),
                 "max": round(mem["total"] / 1e9, 1) or 1, "unit": "GB",
                 "hint": _form("available", v=_gb(mem['avail']))},
                {"type": "progress", "label": t("Disk"), "value": dsk["pct"], "max": 100, "format": "percent",
                 "hint": _form("free", v=_gb(dsk['free']))},
                *([{"type": "list", "items": [{"title": i["text"], "status": i["level"]} for i in h["issues"]]}]
                  if h["issues"] else []),
                {"type": "markdown", "text": _form("up", v=f"{up_d:.1f} {_form('day')}" if up_d >= 1 else f"{h['uptime_s'] / 3600:.1f} h")}]}


def _not_configured(title: str, link: str) -> dict:
    return {"title": t(title), "link": link, "blocks": [
        {"type": "list", "grid": True, "items": [{"icon": "plug", "title": t("Not configured"), "subtitle": t("Set it up"),
                                                  "href": link}]}]}


def backup(force: bool = False) -> dict:
    from . import health
    if not health.backup_configured():
        return _not_configured("Memory backup", "/settings/backup")
    last = health.last_backup()
    repo = (config.load_config().get("backup") or {}).get("repo", "")
    if last is None:
        return {"title": t("Memory backup"), "link": "/settings/backup", "status": "warn", "blocks": [
            {"type": "stat", "label": t("Last backup"), "value": t("Never"), "hint": repo, "icon": "history"}]}
    age_h = (time.time() - float(last["at"])) / 3600
    status = "error" if last.get("ok") is False else "warn" if age_h > health.BACKUP_MAX_AGE_H else "ok"
    stats = [{"type": "stat", "label": t("Last backup"), "value": ago(last["at"]), "hint": repo, "icon": "history",
              "tone": status if status != "ok" else None}]
    if last.get("files") is not None:
        stats.append({"type": "stat", "label": t("Files"), "value": last.get("files"), "icon": "files"})
    blocks: list[dict] = [{"type": "stats", "items": stats}]
    if last.get("error"):
        blocks.append({"type": "markdown", "text": str(last["error"])[:300]})
    return {"title": t("Memory backup"), "link": "/settings/backup", "status": status, "blocks": blocks}


def telegram(force: bool = False) -> dict:
    try:
        from .telegram import gateway
        st = gateway.status()
    except ImportError:
        st = {"configured": False}
    if not st.get("configured"):
        return _not_configured("Telegram", "/settings/telegram")
    bot = st.get("bot") or {}
    status = "ok" if st.get("running") and not st.get("last_error") else "warn"
    blocks: list[dict] = [{"type": "stats", "items": [
        {"type": "stat", "label": t("Status"), "value": t("Connected") if st.get("running") else t("Stopped"),
         "tone": "ok" if st.get("running") else "warn", "icon": "radio", "live": bool(st.get("running"))},
        {"type": "stat", "label": t("Bot"), "value": f"@{bot['username']}" if bot.get("username") else "-", "icon": "bot"}]}]
    if st.get("last_error"):
        blocks.append({"type": "markdown", "text": str(st["last_error"])[:300]})
    return {"title": t("Telegram"), "link": "/settings/telegram", "status": status, "blocks": blocks}


def _clock(at: float) -> str:
    return dt.datetime.fromtimestamp(at, _zone()).strftime("%H:%M")     # the workspace clock, not the server's


def _reset(at: object) -> str:
    """A reset time: Unix seconds (seen in a turn) or the ISO string of the usage endpoint."""
    if isinstance(at, (int, float)):
        zone = _zone()
        try:
            d = dt.datetime.fromtimestamp(at, zone)
        except (OverflowError, OSError, ValueError):     # 1e300 / -1e15: out of the datetime range
            return ""
        today = dt.datetime.now(zone).date()
        return d.strftime("%H:%M") if d.date() == today else d.strftime("%d/%m %H:%M")
    return str(at)


def _usage_reason(u: dict) -> str:
    """A sentence for why the plan usage is missing (never a bare error code)."""
    reason = u.get("reason") or "?"
    if reason == "no_oauth_credentials":
        return t("Sign Claude in on this server to read the plan usage.")
    if reason == "api_key":
        return t("Plan usage exists only for a Claude subscription (this server uses an API key).")
    if reason == "rate_limited":
        return f"{t('Anthropic limits how often the usage can be read - next reading at')} {_clock(u['retry_at'])}" if u.get("retry_at") \
            else t("Usage data unavailable")
    if reason == "http_401":
        return t("The Claude sign-in was refused: sign in again.")
    return f"{t('Usage data unavailable')} ({reason})"


CUSTOMIZE_ID = "customize"
_EXAMPLES = {
    "en": [
        ("shopping-cart", "Today's Shopify sales", "Orders, revenue, best sellers",
         "Add a dashboard widget that shows today's Shopify orders and revenue."),
        ("trending-up", "Visitors on my website", "Plausible, Google Analytics, Cloudflare...",
         "Add a dashboard widget with my website visitors today and over 7 days. Ask me which analytics tool I use."),
        ("credit-card", "This month's Stripe revenue", "Payments, refunds, new customers",
         "Add a dashboard widget with this month's Stripe revenue, refunds and new customers."),
        ("globe", "Are my sites up?", "Checked every few minutes",
         "Add a dashboard widget that checks every 5 minutes that my websites answer, and shows their status."),
        ("star", "My latest customer reviews", "Google, Trustpilot, app stores...",
         "Add a dashboard widget with my latest customer reviews and the average rating. Ask me where my reviews are."),
        ("sparkles", "Something else...", "Describe it, Harness asks the right questions",
         "I would like a new widget on my dashboard. Ask me the questions you need to build it."),
    ],
    "fr": [
        ("shopping-cart", "Mes ventes Shopify du jour", "Commandes, chiffre d'affaires, meilleures ventes",
         "Ajoute un widget au tableau de bord qui affiche mes commandes et mon chiffre d'affaires Shopify du jour."),
        ("trending-up", "Les visiteurs de mon site", "Plausible, Google Analytics, Cloudflare…",
         "Ajoute un widget au tableau de bord avec les visiteurs de mon site aujourd'hui et sur 7 jours. "
         "Demande-moi quel outil de statistiques j'utilise."),
        ("credit-card", "Mon chiffre Stripe du mois", "Paiements, remboursements, nouveaux clients",
         "Ajoute un widget au tableau de bord avec mon chiffre d'affaires Stripe du mois, les remboursements et les nouveaux clients."),
        ("globe", "Mes sites répondent-ils ?", "Vérifiés toutes les quelques minutes",
         "Ajoute un widget au tableau de bord qui vérifie toutes les 5 minutes que mes sites répondent et affiche leur état."),
        ("star", "Mes derniers avis clients", "Google, Trustpilot, stores d'applis…",
         "Ajoute un widget au tableau de bord avec mes derniers avis clients et la note moyenne. Demande-moi où sont mes avis."),
        ("sparkles", "Autre chose…", "Décrivez-le, Harness pose les bonnes questions",
         "Je voudrais un nouveau widget sur mon tableau de bord. Pose-moi les questions utiles pour le créer."),
    ],
    "es": [
        ("shopping-cart", "Mis ventas de Shopify de hoy", "Pedidos, ingresos, más vendidos",
         "Añade un widget al panel que muestre mis pedidos e ingresos de Shopify de hoy."),
        ("trending-up", "Los visitantes de mi web", "Plausible, Google Analytics, Cloudflare…",
         "Añade un widget al panel con los visitantes de mi web hoy y en los últimos 7 días. "
         "Pregúntame qué herramienta de analítica uso."),
        ("credit-card", "Mis ingresos de Stripe del mes", "Pagos, reembolsos, clientes nuevos",
         "Añade un widget al panel con mis ingresos de Stripe de este mes, los reembolsos y los clientes nuevos."),
        ("globe", "¿Funcionan mis sitios?", "Comprobados cada pocos minutos",
         "Añade un widget al panel que compruebe cada 5 minutos que mis sitios web responden y muestre su estado."),
        ("star", "Mis últimas reseñas de clientes", "Google, Trustpilot, tiendas de apps…",
         "Añade un widget al panel con mis últimas reseñas de clientes y la nota media. Pregúntame dónde están mis reseñas."),
        ("sparkles", "Otra cosa…", "Descríbelo, Harness hace las preguntas adecuadas",
         "Quiero un widget nuevo en mi panel. Hazme las preguntas que necesites para crearlo."),
    ],
    "de": [
        ("shopping-cart", "Meine Shopify-Verkäufe von heute", "Bestellungen, Umsatz, Bestseller",
         "Füge dem Dashboard ein Widget hinzu, das meine Shopify-Bestellungen und meinen Umsatz von heute zeigt."),
        ("trending-up", "Besucher auf meiner Website", "Plausible, Google Analytics, Cloudflare …",
         "Füge dem Dashboard ein Widget mit den Besuchern meiner Website heute und über 7 Tage hinzu. "
         "Frag mich, welches Analysetool ich nutze."),
        ("credit-card", "Mein Stripe-Umsatz diesen Monat", "Zahlungen, Erstattungen, neue Kunden",
         "Füge dem Dashboard ein Widget mit meinem Stripe-Umsatz dieses Monats, den Erstattungen und den neuen Kunden hinzu."),
        ("globe", "Sind meine Websites erreichbar?", "Alle paar Minuten geprüft",
         "Füge dem Dashboard ein Widget hinzu, das alle 5 Minuten prüft, ob meine Websites antworten, und ihren Status zeigt."),
        ("star", "Meine neuesten Kundenbewertungen", "Google, Trustpilot, App-Stores …",
         "Füge dem Dashboard ein Widget mit meinen neuesten Kundenbewertungen und der Durchschnittsnote hinzu. "
         "Frag mich, wo meine Bewertungen stehen."),
        ("sparkles", "Etwas anderes …", "Beschreib es, Harness stellt die richtigen Fragen",
         "Ich möchte ein neues Widget auf meinem Dashboard. Stell mir die Fragen, die du brauchst, um es zu bauen."),
    ],
    "it": [
        ("shopping-cart", "Le mie vendite Shopify di oggi", "Ordini, fatturato, più venduti",
         "Aggiungi un widget alla dashboard che mostri gli ordini e il fatturato Shopify di oggi."),
        ("trending-up", "I visitatori del mio sito", "Plausible, Google Analytics, Cloudflare…",
         "Aggiungi un widget alla dashboard con i visitatori del mio sito oggi e negli ultimi 7 giorni. "
         "Chiedimi quale strumento di analisi uso."),
        ("credit-card", "Il mio fatturato Stripe del mese", "Pagamenti, rimborsi, nuovi clienti",
         "Aggiungi un widget alla dashboard con il fatturato Stripe di questo mese, i rimborsi e i nuovi clienti."),
        ("globe", "I miei siti sono online?", "Controllati ogni pochi minuti",
         "Aggiungi un widget alla dashboard che controlli ogni 5 minuti che i miei siti rispondano e ne mostri lo stato."),
        ("star", "Le ultime recensioni dei clienti", "Google, Trustpilot, store di app…",
         "Aggiungi un widget alla dashboard con le ultime recensioni dei clienti e il voto medio. "
         "Chiedimi dove sono le mie recensioni."),
        ("sparkles", "Qualcos'altro…", "Descrivilo, Harness fa le domande giuste",
         "Vorrei un nuovo widget sulla mia dashboard. Fammi le domande che ti servono per crearlo."),
    ],
    "pt": [
        ("shopping-cart", "Minhas vendas Shopify de hoje", "Pedidos, faturamento, mais vendidos",
         "Adicione um widget ao painel que mostre meus pedidos e meu faturamento Shopify de hoje."),
        ("trending-up", "Os visitantes do meu site", "Plausible, Google Analytics, Cloudflare…",
         "Adicione um widget ao painel com os visitantes do meu site hoje e nos últimos 7 dias. "
         "Pergunte qual ferramenta de análise eu uso."),
        ("credit-card", "Meu faturamento Stripe do mês", "Pagamentos, reembolsos, novos clientes",
         "Adicione um widget ao painel com meu faturamento Stripe deste mês, os reembolsos e os novos clientes."),
        ("globe", "Meus sites estão no ar?", "Verificados a cada poucos minutos",
         "Adicione um widget ao painel que verifique a cada 5 minutos se meus sites respondem e mostre o status deles."),
        ("star", "Minhas avaliações mais recentes", "Google, Trustpilot, lojas de apps…",
         "Adicione um widget ao painel com as avaliações mais recentes dos meus clientes e a nota média. "
         "Pergunte onde ficam minhas avaliações."),
        ("sparkles", "Outra coisa…", "Descreva, o Harness faz as perguntas certas",
         "Quero um novo widget no meu painel. Faça as perguntas de que você precisa para criá-lo."),
    ],
    "zh": [
        ("shopping-cart", "今天的 Shopify 销售", "订单、营收、畅销商品",
         "在仪表盘上添加一个小组件，显示我今天的 Shopify 订单和营收。"),
        ("trending-up", "我的网站访客", "Plausible、Google Analytics、Cloudflare……",
         "在仪表盘上添加一个小组件，显示我的网站今天和最近 7 天的访客数。先问我用的是哪个统计工具。"),
        ("credit-card", "本月的 Stripe 营收", "付款、退款、新客户",
         "在仪表盘上添加一个小组件，显示本月的 Stripe 营收、退款和新客户。"),
        ("globe", "我的网站在线吗？", "每隔几分钟检查一次",
         "在仪表盘上添加一个小组件，每 5 分钟检查一次我的网站是否有响应，并显示它们的状态。"),
        ("star", "最新的客户评价", "Google、Trustpilot、应用商店……",
         "在仪表盘上添加一个小组件，显示我最新的客户评价和平均评分。先问我评价在哪里。"),
        ("sparkles", "其他……", "描述一下，Harness 会问对问题",
         "我想在仪表盘上加一个新的小组件。请问我构建它所需的问题。"),
    ],
    "ja": [
        ("shopping-cart", "今日の Shopify の売上", "注文、売上、売れ筋商品",
         "今日の Shopify の注文と売上を表示するウィジェットをダッシュボードに追加してください。"),
        ("trending-up", "サイトの訪問者", "Plausible、Google Analytics、Cloudflare…",
         "今日と過去 7 日間のサイト訪問者数を表示するウィジェットをダッシュボードに追加してください。"
         "どのアクセス解析ツールを使っているか、私に聞いてください。"),
        ("credit-card", "今月の Stripe の売上", "支払い、返金、新規顧客",
         "今月の Stripe の売上、返金、新規顧客を表示するウィジェットをダッシュボードに追加してください。"),
        ("globe", "サイトは稼働していますか？", "数分ごとに確認",
         "私のサイトが応答するかを 5 分ごとに確認し、その状態を表示するウィジェットをダッシュボードに追加してください。"),
        ("star", "最新のカスタマーレビュー", "Google、Trustpilot、アプリストア…",
         "最新のカスタマーレビューと平均評価を表示するウィジェットをダッシュボードに追加してください。"
         "レビューがどこにあるか、私に聞いてください。"),
        ("sparkles", "その他…", "説明してください。Harness が必要な質問をします",
         "ダッシュボードに新しいウィジェットが欲しいです。作るのに必要な質問を私にしてください。"),
    ],
}
_CUSTOMIZE_TEXT = {
    "en": {"intro": "**This dashboard is built by talking.** In any session, ask \"add a widget that shows...\": "
                    "Harness writes it in your extensions, it appears here, and updates never touch it. Try one:",
           "pages": "Need more than a card? Ask for a whole page (a client list, an order tracker...): "
                    "[see how](/x/pages).",
           "hide": "Hide this card with **Edit layout**."},
    "fr": {"intro": "**Ce tableau de bord se construit en parlant.** Dans n'importe quelle session, demandez « ajoute "
                    "un widget qui affiche… » : Harness l'écrit dans vos extensions, il apparaît ici, et les mises à "
                    "jour n'y touchent jamais. Essayez :",
           "pages": "Besoin de plus qu'une carte ? Demandez une page entière (fichier clients, suivi de commandes…) : "
                    "[voir comment](/x/pages).",
           "hide": "Masquez ce bloc avec **Modifier la disposition**."},
    "es": {"intro": "**Este panel se construye hablando.** En cualquier sesión, pide «añade un widget que muestre…»: "
                    "Harness lo escribe en tus extensiones, aparece aquí y las actualizaciones nunca lo tocan. "
                    "Prueba uno:",
           "pages": "¿Necesitas más que una tarjeta? Pide una página entera (una lista de clientes, un seguimiento de "
                    "pedidos…): [mira cómo](/x/pages).",
           "hide": "Oculta esta tarjeta con **Editar diseño**."},
    "de": {"intro": "**Dieses Dashboard entsteht im Gespräch.** Bitte in einer beliebigen Sitzung „füge ein Widget "
                    "hinzu, das … zeigt“: Harness schreibt es in deine Erweiterungen, es erscheint hier, und Updates "
                    "fassen es nie an. Probier eins aus:",
           "pages": "Brauchst du mehr als eine Karte? Bitte um eine ganze Seite (eine Kundenliste, eine "
                    "Bestellverfolgung …): [so geht's](/x/pages).",
           "hide": "Blende diese Karte mit **Layout bearbeiten** aus."},
    "it": {"intro": "**Questa dashboard si costruisce parlando.** In qualsiasi sessione, chiedi \"aggiungi un widget "
                    "che mostri…\": Harness lo scrive nelle tue estensioni, compare qui e gli aggiornamenti non lo "
                    "toccano mai. Provane uno:",
           "pages": "Ti serve più di una card? Chiedi una pagina intera (un elenco clienti, il monitoraggio degli "
                    "ordini…): [scopri come](/x/pages).",
           "hide": "Nascondi questa card con **Modifica layout**."},
    "pt": {"intro": "**Este painel se constrói conversando.** Em qualquer sessão, peça \"adicione um widget que "
                    "mostre…\": o Harness o escreve nas suas extensões, ele aparece aqui e as atualizações nunca "
                    "mexem nele. Experimente um:",
           "pages": "Precisa de mais que um card? Peça uma página inteira (uma lista de clientes, um acompanhamento de "
                    "pedidos…): [veja como](/x/pages).",
           "hide": "Oculte este card com **Editar layout**."},
    "zh": {"intro": "**这个仪表盘是聊出来的。**在任意会话中说“添加一个显示……的小组件”："
                    "Harness 会把它写进你的扩展，它就出现在这里，更新也绝不会动它。试试看：",
           "pages": "一张卡片不够用？可以要一整个页面（客户列表、订单跟踪……）：[查看方法](/x/pages)。",
           "hide": "用**编辑布局**隐藏这张卡片。"},
    "ja": {"intro": "**このダッシュボードは会話で作れます。**どのセッションでも「…を表示するウィジェットを追加して」と"
                    "頼んでください。Harness があなたの拡張機能に書き込み、ここに表示されます。アップデートで"
                    "変更されることはありません。試してみましょう：",
           "pages": "カードだけでは足りませんか？ページ全体（顧客リスト、注文の追跡…）を頼めます："
                    "[方法を見る](/x/pages)。",
           "hide": "**レイアウトを編集**でこのカードを非表示にできます。"},
}


def ask_href(prompt: str) -> str:
    """A new session in the Harness topic with `prompt` already typed in."""
    from urllib.parse import quote
    from .cmd_core import update_topic
    path = "projects/" + update_topic().replace("/", "/topics/", 1)
    return f"/sessions?path={quote(path, safe='/')}&new=1&prompt={quote(prompt, safe='')}"


def customize(force: bool = False) -> dict:
    lang = config.language()
    txt = _CUSTOMIZE_TEXT.get(lang, _CUSTOMIZE_TEXT["en"])
    guide = (config.workspace() / "extensions" / "pages" / "manifest.json").is_file()   # the "Your pages" guide
    outro = f"{txt['pages']} {txt['hide']}" if guide else txt["hide"]
    items = [{"icon": icon, "title": title, "subtitle": sub, "href": ask_href(prompt)}
             for icon, title, sub, prompt in _EXAMPLES.get(lang, _EXAMPLES["en"])]
    return {"title": t("Make it yours"), "blocks": [
        {"type": "markdown", "text": txt["intro"]},
        {"type": "list", "grid": True, "items": items},
        {"type": "markdown", "text": outro}]}


def default_hidden() -> set[str]:
    """Shown on demand only (Edit layout): duplicates of other cards, and modules that are not set up."""
    return {"crons", "backup", "telegram"}


# ---- registry -------------------------------------------------------------------------------
def _stat_sig(p: Any) -> tuple | None:
    try:
        st = os.stat(p)
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _crons_sig() -> tuple:
    """What the crons / day cards are computed from: jobs.json, runs.jsonl (appended by `maxxing cron
    run`, another process), the lock files (truncated when a run starts) and config.json (language,
    time zone)."""
    from . import crons as cr
    locks = []
    try:
        with os.scandir(config.state_dir("crons", "locks")) as it:
            locks = sorted((e.name, e.stat().st_mtime_ns) for e in it)
    except OSError:
        pass
    return (_stat_sig(cr.jobs_path()), _stat_sig(cr.runs_path()), _stat_sig(config.config_path()), tuple(locks))


@dataclass(frozen=True)
class Builtin:
    id: str
    title: str
    icon: str
    span: int
    fn: Callable[[bool], dict]
    available: Callable[[], bool] = lambda: True
    sig: Callable[[], tuple] | None = None     # cached while unchanged, at most CARD_CACHE_S (force: recompute)


CARD_CACHE_S = 10.0
_card_lock = threading.Lock()
_cards: dict[str, tuple[float, tuple, dict]] = {}   # id -> (at, sig, card)


# Default order (a saved layout wins): activity + server, the day + tasks, then the rest; extension widgets
# follow, and "Make it yours" always comes last until the user moves it.
BUILTINS: list[Builtin] = [
    Builtin("activity", "Activity", "messages-square", 2, activity),
    Builtin("server", "Server", "server", 1, server),
    Builtin("day", "Today's schedule", "calendar-clock", 2, day, sig=_crons_sig),
    Builtin("tasks", "Tasks", "list-checks", 1, tasks, available=lambda: bool(config.load_config().get("tasks_page"))),
    Builtin("crons", "Scheduled jobs", "clock", 1, crons, sig=_crons_sig),
    Builtin("backup", "Memory backup", "database-backup", 1, backup),
    Builtin("telegram", "Telegram", "send", 1, telegram),
    Builtin(CUSTOMIZE_ID, "Make it yours", "sparkles", 3, customize),
]


def available() -> list[Builtin]:
    return [b for b in BUILTINS if b.available()]


def card(wid: str, force: bool = False) -> dict[str, Any]:
    """Compute one built-in card (raises KeyError if unknown, other errors propagate)."""
    b = next((x for x in BUILTINS if x.id == wid), None)
    if b is None:
        raise KeyError(wid)
    sig = b.sig() if b.sig else None
    if sig is not None and not force:
        with _card_lock:
            hit = _cards.get(wid)
        if hit and hit[1] == sig and time.time() - hit[0] < CARD_CACHE_S:
            return copy.deepcopy(hit[2])
    c = strip_none(b.fn(force))
    c.setdefault("updated", time.time())
    if sig is not None:
        with _card_lock:
            _cards[wid] = (time.time(), sig, copy.deepcopy(c))
    return c


def invalidate_cards() -> None:
    with _card_lock:
        _cards.clear()


def strip_none(v: Any) -> Any:
    """Drop None values from dicts (optional Card fields are absent, never null)."""
    if isinstance(v, dict):
        return {k: strip_none(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [strip_none(x) for x in v]
    return v
