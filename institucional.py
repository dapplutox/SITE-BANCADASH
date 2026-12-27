"""Páginas institucionais do ARBIX. Somente texto; não acessa o banco de dados."""
import html
import os

UPDATED = "27/12/2026"

# Campos editáveis: defina a variável no serviço para preencher, sem mexer no código.
FIELDS = {
    "responsavel": ("ARBIX_RESPONSAVEL", "nome ou razão social do responsável"),
    "documento": ("ARBIX_DOCUMENTO", "CNPJ ou CPF"),
    "endereco": ("ARBIX_ENDERECO", "endereço"),
    "email": ("ARBIX_EMAIL_CONTATO", "e-mail de contato"),
    "privacidade": ("ARBIX_EMAIL_PRIVACIDADE", "e-mail de privacidade"),
    "foro": ("ARBIX_FORO", "comarca do foro"),
}


def field(name):
    variable, label = FIELDS[name]
    value = os.environ.get(variable, "").strip()
    if not value and name == "privacidade":
        value = os.environ.get(FIELDS["email"][0], "").strip()
    if not value:
        return "<em>[a preencher: " + label + "]</em>"
    return html.escape(value)


PAGES = {
    "/privacidade": (
        "Política de Privacidade",
        """
<p>Esta política explica como o ARBIX trata dados pessoais, nos termos da Lei nº 13.709/2018 (LGPD).</p>
<h2>Controlador</h2>
<p>{responsavel} — {documento} — {endereco}. Canal de privacidade: {privacidade}.</p>
<h2>Dados coletados</h2>
<ul>
<li>Conta: nome de usuário e senha. A senha é guardada somente como código derivado (PBKDF2), nunca em texto.</li>
<li>Registros que você insere: banca, entradas, surebets, apostas, custos, aportes, retiradas, metas e cotações.</li>
<li>Casas de apostas: nome da casa, apelido da conta e, se informado, endereço público de carteira.</li>
<li>Prints de bilhetes que você anexa. Eles podem conter outros dados pessoais visíveis na imagem.</li>
<li>Dados técnicos: endereço IP e requisições registrados nos logs do servidor, e o cookie de sessão.</li>
</ul>
<h2>Finalidades e bases legais</h2>
<ul>
<li>Criar e autenticar sua conta e exibir seus registros: execução do serviço que você solicitou.</li>
<li>Segurança, prevenção de acessos indevidos e diagnóstico de falhas: legítimo interesse.</li>
<li>Cumprimento de obrigações legais ou regulatórias, quando houver.</li>
</ul>
<h2>Armazenamento</h2>
<p>Os dados ficam em um banco de dados no provedor de hospedagem Railway, em servidores na região de Amsterdã (Países Baixos), o que envolve transferência internacional de dados. São mantidos enquanto a conta existir, ressalvadas as obrigações legais de retenção.</p>
<h2>Compartilhamento</h2>
<p>Não vendemos dados. O provedor de hospedagem processa os dados para manter o sistema no ar. Para cotações, o servidor consulta Binance, Frankfurter (Banco Central Europeu) e AwesomeAPI sem enviar dados da sua conta. A leitura de prints é feita no próprio servidor do ARBIX. Se você conectar a MetaMask, a consulta é somente de leitura e acontece no seu navegador. Dados podem ser fornecidos a autoridades quando a lei exigir.</p>
<h2>Seus direitos</h2>
<p>Você pode pedir confirmação do tratamento, acesso, correção, anonimização, portabilidade, informação sobre compartilhamento, exclusão e revogação de consentimento. Para acessar seus dados, entre na conta e use <strong>Privacidade &gt; Baixar meus dados</strong>. Para os demais pedidos, inclusive a exclusão da conta, escreva para {privacidade} informando seu nome de usuário. Poderemos pedir a confirmação de que a conta é sua.</p>
<p>A exclusão respeita a legislação aplicável: dados cuja retenção seja obrigatória ou necessária ao exercício regular de direitos podem ser conservados pelo prazo legal. Você também pode reclamar à Autoridade Nacional de Proteção de Dados (ANPD).</p>
<h2>Segurança</h2>
<p>A conexão é protegida por HTTPS e cada usuário acessa somente os próprios registros. Nenhum sistema é isento de riscos; use uma senha exclusiva e não a compartilhe.</p>
<h2>Alterações</h2>
<p>Mudanças nesta política são publicadas nesta página, com nova data de atualização.</p>
""",
    ),
    "/termos": (
        "Termos de Uso",
        """
<p>Ao usar o ARBIX você concorda com estes termos.</p>
<h2>O serviço</h2>
<p>O ARBIX é uma ferramenta para registrar e acompanhar operações de arbitragem esportiva. Não é casa de apostas, não recebe nem movimenta dinheiro, não executa apostas e não presta consultoria financeira.</p>
<h2>Sua conta</h2>
<p>Você é responsável por manter a senha em sigilo e pelas atividades feitas na sua conta. O uso é destinado a maiores de 18 anos.</p>
<h2>Seus registros</h2>
<p>Os valores, odds, resultados e cotações exibidos dependem do que você informa ou importa. Confira os dados lidos de prints e as cotações antes de salvar. Mantenha seus próprios comprovantes.</p>
<h2>Uso permitido</h2>
<p>Não é permitido usar o serviço para atividade ilícita, tentar acessar dados de terceiros, sobrecarregar o sistema ou contornar proteções. Você deve cumprir a lei do seu local e as regras das casas de apostas que utiliza.</p>
<h2>Responsabilidade</h2>
<p>Não há garantia de lucro nem de disponibilidade ininterrupta. Na extensão permitida pela lei, o ARBIX não responde por perdas em apostas, limitação de contas em casas, variação cambial ou erros nos dados informados. Nada aqui afasta direitos do consumidor.</p>
<h2>Encerramento</h2>
<p>Você pode pedir a exclusão da conta pelo canal de privacidade. Contas que violem estes termos podem ser suspensas.</p>
<h2>Lei e foro</h2>
<p>Aplica-se a lei brasileira. Foro: {foro}, sem prejuízo do foro do domicílio do consumidor.</p>
""",
    ),
    "/cookies": (
        "Política de Cookies",
        """
<p>Cookies e armazenamento local são pequenas informações guardadas no seu navegador.</p>
<h2>Essenciais e de funcionamento</h2>
<ul>
<li><strong>bancadash_session</strong> (cookie): mantém você conectado por até 7 dias. O nome técnico foi mantido para não desconectar usuários.</li>
<li><strong>panel-theme</strong>: tema claro ou escuro escolhido por você.</li>
<li><strong>panel-hidden-balances</strong>: valores que você optou por ocultar.</li>
<li><strong>ticket-intake-conversion-mode</strong>: sua preferência de conversão de USDT.</li>
<li><strong>arbix-cookie-consent</strong>: sua escolha sobre cookies.</li>
</ul>
<h2>Opcionais</h2>
<p>Hoje o ARBIX não usa cookies de análise, publicidade ou rastreamento. Se algum for adicionado, só funcionará com o seu consentimento.</p>
<h2>Suas escolhas</h2>
<p>Você pode mudar ou revogar sua escolha a qualquer momento:</p>
<p class="privacy-actions"><button type="button" data-cookie-preferences>Alterar preferências de cookies</button></p>
<p>Apagar os cookies no navegador encerra a sessão.</p>
""",
    ),
    "/reembolso": (
        "Reembolso e Cancelamento",
        """
<p>O ARBIX não processa pagamentos nem possui assinatura cobrada dentro da plataforma.</p>
<p>Se houver um plano contratado por fora, as condições de cobrança, cancelamento e reembolso devem ser informadas antes da contratação. Nas contratações a distância, o consumidor tem 7 dias para desistir, conforme o art. 49 do Código de Defesa do Consumidor.</p>
<p>Dúvidas: {email}.</p>
<p>O dinheiro apostado nas casas de apostas não passa pelo ARBIX; pedidos sobre esses valores devem ser feitos à própria casa.</p>
""",
    ),
    "/propriedade-intelectual": (
        "Propriedade Intelectual",
        """
<p>O nome ARBIX, o logotipo, a interface, o código e os textos da plataforma pertencem a {responsavel} ou são usados com autorização. É proibido copiar, revender ou distribuir sem permissão por escrito.</p>
<p>Os registros e prints que você envia continuam sendo seus. Você nos autoriza a armazená-los e processá-los apenas para prestar o serviço.</p>
<p>Nomes de casas de apostas, moedas, MetaMask, Binance e outros serviços são marcas dos respectivos titulares, citadas apenas para identificação. Não há afiliação ou endosso.</p>
<p>Para comunicar uma possível violação, escreva para {email}.</p>
""",
    ),
    "/aviso-de-risco": (
        "Aviso de Responsabilidade sobre Apostas",
        """
<ul>
<li>O ARBIX é uma ferramenta de gerenciamento de operações.</li>
<li>A plataforma não garante lucro.</li>
<li>Surebets envolvem riscos: odds podem mudar, apostas podem ser limitadas ou anuladas, contas podem ser restringidas e o câmbio pode variar.</li>
<li>Os resultados exibidos dependem das informações registradas pelos usuários.</li>
<li>Resultados anteriores não garantem resultados futuros.</li>
</ul>
<p>Lucro projetado é uma estimativa calculada a partir dos dados informados, não uma promessa de resultado.</p>
<p>Apostas são proibidas para menores de 18 anos. Não aposte dinheiro que faça falta. Se apostar deixou de estar sob controle, procure ajuda: o CVV atende pelo telefone 188, e o SUS oferece atendimento em saúde mental nos CAPS.</p>
""",
    ),
    "/sobre": (
        "Sobre o ARBIX",
        """
<p><strong>ARBIX — Arbitrage Management Platform.</strong><br>Controle. Estratégia. Inteligência.</p>
<p>O ARBIX organiza operações de arbitragem esportiva: registro de surebets e apostas, conversão de moedas, acompanhamento da banca, histórico financeiro e relatórios mensais.</p>
<p>É uma ferramenta de gerenciamento. Não garante lucro e não recebe apostas.</p>
<p>Responsável: {responsavel} — {documento}.</p>
""",
    ),
    "/contato": (
        "Contato e Suporte",
        """
<h2>Suporte</h2>
<p>{email}</p>
<h2 id="privacidade">Privacidade e dados pessoais</h2>
<p>{privacidade}</p>
<p>Para pedir acesso, correção, exclusão da conta ou revogar um consentimento, informe seu nome de usuário e o que deseja. Nunca envie sua senha.</p>
<h2>Responsável</h2>
<p>{responsavel}<br>{documento}<br>{endereco}</p>
""",
    ),
}

LINKS = (
    ("/sobre", "Sobre"),
    ("/privacidade", "Privacidade"),
    ("/termos", "Termos de Uso"),
    ("/cookies", "Cookies"),
    ("/reembolso", "Reembolso"),
    ("/propriedade-intelectual", "Propriedade intelectual"),
    ("/aviso-de-risco", "Aviso sobre apostas"),
    ("/contato", "Contato e suporte"),
)

COOKIE_BANNER = """<section id="cookie-banner" class="cookie-banner" aria-labelledby="cookie-title" hidden>
<h2 id="cookie-title">Cookies</h2>
<p>Usamos cookies e armazenamento local essenciais para o login e suas preferências. Não há rastreadores. <a href="/cookies">Política de Cookies</a></p>
<div id="cookie-options" class="cookie-options" hidden>
<label><input type="checkbox" checked disabled> Essenciais (sempre ativos)</label>
<label><input type="checkbox" id="cookie-analytics"> Análise de uso (opcional; nenhum em uso hoje)</label>
<div class="cookie-actions"><button type="button" id="cookie-save">Salvar preferências</button></div>
</div>
<div class="cookie-actions">
<button type="button" id="cookie-accept">Aceitar todos</button>
<button type="button" id="cookie-reject">Recusar não essenciais</button>
<button type="button" id="cookie-customize" aria-expanded="false" aria-controls="cookie-options">Personalizar</button>
</div>
</section>"""

THEME_SCRIPT = """<script>
let theme;
try { theme = localStorage.getItem('panel-theme'); } catch {}
if (theme !== 'dark' && theme !== 'light') theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
document.documentElement.dataset.theme = theme;
</script>"""

# Mesmas cores do painel.
TOKENS = """<style>
:root{--surface:#fff;--page:#f4f7f8;--ink:#142b36;--muted:#526a73;--line:#dce6e9;--primary-border:#0f8b83;--brown:#06665f;color-scheme:light}
:root[data-theme="dark"]{--surface:#14232d;--page:#0d1720;--ink:#e8f1f3;--muted:#a6bbc1;--line:#29404a;--primary-border:#287f78;--brown:#6ed4c5;color-scheme:dark}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:16px Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
</style>"""


def footer():
    links = "".join('<a href="{0}">{1}</a>'.format(*link) for link in LINKS)
    return (
        '<footer class="arbix-footer">'
        "<p>O ARBIX é uma ferramenta de gerenciamento e não garante lucro. Surebets envolvem riscos, "
        "os resultados dependem dos dados registrados e resultados anteriores não garantem resultados futuros.</p>"
        '<nav aria-label="Institucional">' + links + "</nav>"
        "<p>© ARBIX · Controle. Estratégia. Inteligência.</p></footer>"
    )


def render(path):
    """HTML da página institucional, ou None se o caminho não for uma delas."""
    if path not in PAGES:
        return None
    title, content = PAGES[path]
    content = content.format(**{name: field(name) for name in FIELDS})
    return (
        '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>" + title + " • ARBIX</title>"
        '<meta name="description" content="' + title + ' do ARBIX, plataforma de gestão de arbitragem esportiva.">'
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
        + THEME_SCRIPT + TOKENS
        + '<link rel="stylesheet" href="/arbix.css"></head><body>'
        '<a class="skip-link" href="#conteudo">Pular para o conteúdo</a>'
        '<div class="arbix-doc"><header class="top"><a class="brand" href="/">'
        '<span class="brand-mark"><img src="/favicon.svg" alt="" width="40" height="40"></span>'
        '<span class="brand-copy"><strong>ARBIX</strong><small>ARBITRAGE MANAGEMENT PLATFORM</small></span></a>'
        '<a href="/">Voltar ao painel</a></header>'
        '<main id="conteudo" tabindex="-1"><h1>' + title + "</h1>" + content
        + "<p><small>Atualizado em " + UPDATED + ".</small></p></main></div>"
        + footer() + COOKIE_BANNER + '<script src="/arbix.js"></script></body></html>'
    ).encode("utf-8")
