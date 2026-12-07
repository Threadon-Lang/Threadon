from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto


class TokenType(Enum):
    IDENT = auto()
    TYPE = auto()
    NUMBER = auto()
    STRING = auto()
    FSTRING = auto()
    TSTRING = auto()
    NEWLINE = auto()
    INDENT = auto()
    DEDENT = auto()
    EOF = auto()

    DEF = auto()
    PUREDEF = auto()
    KERNELDEF = auto()
    IF = auto()
    ELIF = auto()
    ELSE = auto()
    WHILE = auto()
    FOR = auto()
    IN = auto()
    RETURN = auto()
    BREAK = auto()
    CONTINUE = auto()
    AND = auto()
    OR = auto()
    NOT = auto()
    NONE = auto()
    CLASS = auto()
    STRUCT = auto()
    TRUE = auto()
    FALSE = auto()
    THREAD = auto()
    ON = auto()
    COMPTIME = auto()
    PYTHON = auto()

    COLON = auto()
    COMMA = auto()
    LPAREN = auto()
    RPAREN = auto()
    LBRACKET = auto()
    RBRACKET = auto()
    LBRACE = auto()
    RBRACE = auto()
    ASSIGN = auto()
    ARROW = auto()

    POWER = auto()
    PLUS = auto()
    MINUS = auto()
    MUL = auto()
    DIV = auto()
    MOD = auto()
    EQ = auto()
    NEQ = auto()
    LT = auto()
    GT = auto()
    LE = auto()
    GE = auto()

    PLUS_ASSIGN = auto()
    MINUS_ASSIGN = auto()
    MUL_ASSIGN = auto()
    DIV_ASSIGN = auto()
    MOD_ASSIGN = auto()
    FLOORDIV = auto()
    FLOORDIV_ASSIGN = auto()


    IMPORT = auto()
    FROM = auto()
    LAZYIMPORT = auto()
    LAZYFROM = auto()
    AS = auto()

    DOT = auto()
    CARET = auto()
    PIPE = auto()


@dataclass
class Token:
    type: TokenType
    value: str | None = None
    line: int = 0
    col: int = 0


KEYWORDS = {
    "def": TokenType.DEF,
    "puredef": TokenType.PUREDEF,
    "kerneldef": TokenType.KERNELDEF,
    "if": TokenType.IF,
    "elif": TokenType.ELIF,
    "else": TokenType.ELSE,
    "while": TokenType.WHILE,
    "for": TokenType.FOR,
    "in": TokenType.IN,
    "return": TokenType.RETURN,
    "break": TokenType.BREAK,
    "continue": TokenType.CONTINUE,
    "and": TokenType.AND,
    "or": TokenType.OR,
    "not": TokenType.NOT,
    "None": TokenType.NONE,
    "class": TokenType.CLASS,
    "struct": TokenType.STRUCT,
    "True": TokenType.TRUE,
    "False": TokenType.FALSE,
    "thread": TokenType.THREAD,
    "on": TokenType.ON,
    "comptime": TokenType.COMPTIME,
    "import": TokenType.IMPORT,
    "from": TokenType.FROM,
    "lazyimport": TokenType.LAZYIMPORT,
    "lazyfrom": TokenType.LAZYFROM,
    "as": TokenType.AS,
    "python": TokenType.PYTHON,
}

TYPES = {
    "Int8", "Int16", "Int32", "Int64", "Int256",
    "UInt8", "UInt16", "UInt32", "UInt64", "UInt256",
    "Float16", "Float32", "Float64",
    "Bool", "String",
    "NoneType",
    "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString",
    "python",  # for python { ... } expressions
    "Int", "Float", "Number", "Builtin",
}


class Lexer:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0
        self.line = 1
        self.col = 1
        self.current_char = text[0] if text else None

        self.indent_stack = [0]
        self.previous_was_newline = True
        self.pending_dedents = 0
        self.bracket_depth = 0  # tracks ( ) [ ] { } nesting for implicit line continuation
        self.in_string = False  # true when inside a string literal
        self._last_token_type = None  # Track last token type for context (e.g., import/from)


    def advance(self):
        if self.current_char == "\n":
            self.line += 1
            self.col = 1
        else:
            self.col += 1

        self.pos += 1
        self.current_char = self.text[self.pos] if self.pos < len(self.text) else None

    def _at_import_context(self) -> bool:
        """Check if we're in an import/from context where 'python' should be treated as identifier."""
        return self._last_token_type in (TokenType.IMPORT, TokenType.FROM)
    
    def _update_bracket_depth(self, ch: str):
        if self.in_string:
            return
        if ch in "([{":
            self.bracket_depth += 1
        elif ch in ")]}":
            self.bracket_depth = max(0, self.bracket_depth - 1)


    def peek(self):
        nxt = self.pos + 1
        return self.text[nxt] if nxt < len(self.text) else None


    def skip_comment(self):
        while self.current_char is not None and self.current_char != "\n":
            self.advance()


    def skip_whitespace(self):
        while self.current_char == " ":
            self.advance()

    def lex_indent(self):
        count = 0

        while self.current_char == " ":
            count += 1
            self.advance()

        if self.current_char == "\n" or self.current_char is None:
            return None

        if self.current_char == "#":
            self.skip_comment()
            return None

        # Suppress indent/dedent when inside brackets
        if self.bracket_depth > 0:
            self.previous_was_newline = False
            return None

        if count > self.indent_stack[-1]:
            self.indent_stack.append(count)
            self.previous_was_newline = False
            return Token(TokenType.INDENT, count, self.line, self.col)

        while count < self.indent_stack[-1]:
            self.indent_stack.pop()
            self.pending_dedents += 1

        self.previous_was_newline = False

        if self.pending_dedents:
            self.pending_dedents -= 1
            return Token(TokenType.DEDENT, count, self.line, self.col)

        return None


    def string(self):
        start_line, start_col = self.line, self.col
        self.in_string = True
        self.advance()
        result = ""

        while self.current_char is not None and self.current_char != '"':
            if self.current_char == "\\":
                self.advance()
                if self.current_char is None:
                    raise SyntaxError(
                        f"Unterminated string literal at line {start_line}, "
                        f"col {start_col}"
                    )
                escapes = {"n": "\n", "t": "\t", '"': '"'}
                result += escapes.get(self.current_char, self.current_char)
            else:
                result += self.current_char
            self.advance()

        if self.current_char is None:
            self.in_string = False
            raise SyntaxError(
                f"Unterminated string literal at line {start_line}, col {start_col}"
            )
        self.advance()
        self.in_string = False
        tok = Token(TokenType.STRING, result, start_line, start_col)
        self._last_token_type = tok.type
        return tok

    def prefixed_string(self):
        prefix = self.current_char
        start_line, start_col = self.line, self.col
        self.in_string = True
        self.advance()
        self.advance()
        result = ""
        depth = 0

        while self.current_char is not None:
            c = self.current_char

            if c == "\\":
                result += c
                self.advance()
                if self.current_char is not None:
                    result += self.current_char
                    self.advance()
                continue

            if c == '"':
                if depth == 0:
                    self.advance()
                    self.in_string = False
                    tok_type = (
                        TokenType.FSTRING
                        if prefix == "f"
                        else TokenType.TSTRING
                    )
                    tok = Token(tok_type, result, start_line, start_col)
                    self._last_token_type = tok.type
                    return tok

                result += c
                self.advance()

                while self.current_char is not None:
                    if self.current_char == "\\":
                        result += self.current_char
                        self.advance()
                        if self.current_char is not None:
                            result += self.current_char
                            self.advance()
                        continue
                    if self.current_char == '"':
                        result += self.current_char
                        self.advance()
                        break
                    result += self.current_char
                    self.advance()
                continue

            if c == "{":
                depth += 1
                result += c
                self.advance()
                continue

            if c == "}":
                if depth > 0:
                    depth -= 1
                result += c
                self.advance()
                continue

            result += c
            self.advance()

        self.in_string = False
        raise SyntaxError(
            f"Unterminated string literal at line {start_line}, col {start_col}"
        )


    def number(self):
        start_line, start_col = self.line, self.col
        result = ""

        has_dot = False
        has_exp = False

        while self.current_char is not None and self.current_char.isdigit():
            result += self.current_char
            self.advance()

        while self.current_char is not None:
            ch = self.current_char

            if ch == "_":
                if not (result[-1].isdigit() and self.peek() and self.peek().isdigit()):
                    raise SyntaxError(f"Invalid number literal at line {start_line}, col {start_col}")

                result += ch
                self.advance()

                while self.current_char is not None and self.current_char.isdigit():
                    result += self.current_char
                    self.advance()

                continue

            if ch == ".":
                if has_dot or has_exp:
                    raise SyntaxError(f"Invalid number literal at line {start_line}, col {start_col}")
                has_dot = True
                result += ch
                self.advance()

                if self.current_char is None or not self.current_char.isdigit():
                    raise SyntaxError(f"Invalid number literal at line {start_line}, col {start_col}")

                while self.current_char is not None and self.current_char.isdigit():
                    result += self.current_char
                    self.advance()

                continue

            if ch in "eE":
                if has_exp:
                    raise SyntaxError(f"Invalid number literal at line {start_line}, col {start_col}")
                has_exp = True
                result += ch
                self.advance()

                if self.current_char is not None and self.current_char in "+-":
                    result += self.current_char
                    self.advance()

                if self.current_char is None or not self.current_char.isdigit():
                    raise SyntaxError(f"Invalid number literal at line {start_line}, col {start_col}")

                while self.current_char is not None and self.current_char.isdigit():
                    result += self.current_char
                    self.advance()

                continue

            if ch.isalpha():
                raise SyntaxError(f"Invalid number literal at line {start_line}, col {start_col}")

            break

        tok = Token(TokenType.NUMBER, result, start_line, start_col)
        self._last_token_type = tok.type
        return tok

    def identifier(self):
        start_line, start_col = self.line, self.col
        result = ""

        while self.current_char is not None and (
            self.current_char.isalnum() or self.current_char in "_"
        ):
            result += self.current_char
            self.advance()

        # "python" is a keyword only when starting a python expression (python { ... })
        # Not when used as a module name in import/from statements
        if result == "python" and self._at_import_context():
            return Token(TokenType.IDENT, result, start_line, start_col)

        if result in KEYWORDS:
            tok = Token(KEYWORDS[result], result, start_line, start_col)
            self._last_token_type = tok.type
            return tok

        if result in TYPES:
            tok = Token(TokenType.TYPE, result, start_line, start_col)
            self._last_token_type = tok.type
            return tok

        tok = Token(TokenType.IDENT, result, start_line, start_col)
        self._last_token_type = tok.type
        return tok
    def next_token(self):
        while self.current_char is not None:

            if self.pending_dedents:
                self.pending_dedents -= 1
                return Token(TokenType.DEDENT, None, self.line, self.col)

            if self.current_char == "\n":
                self.advance()
                self.previous_was_newline = True
                # Only emit NEWLINE if not inside brackets
                if self.bracket_depth == 0:
                    return Token(TokenType.NEWLINE, None, self.line, self.col)
                # Inside brackets: treat newline as whitespace and continue
                continue

            if self.col == 1 and self.previous_was_newline:
                indent_token = self.lex_indent()

                if indent_token is not None:
                    return indent_token

                continue

            if self.current_char == "#":
                self.skip_comment()
                self.previous_was_newline = True
                continue

            if self.current_char.isspace() and self.col != 1:
                self.skip_whitespace()
                continue

            if self.current_char in "ft" and self.peek() == '"':
                self.previous_was_newline = False
                return self.prefixed_string()

            if self.current_char == '"':
                self.previous_was_newline = False
                return self.string()

            if self.current_char.isdigit():
                self.previous_was_newline = False
                tok = self.number()
                self._last_token_type = tok.type
                return tok

            if self.current_char.isalpha() or self.current_char == "_":
                self.previous_was_newline = False
                tok = self.identifier()
                self._last_token_type = tok.type
                return tok

            if self.current_char == ".":
                self.advance()
                tok = Token(TokenType.DOT, ".", self.line, self.col)
                self._last_token_type = tok.type
                return tok

            if self.current_char == ":":
                self.advance()
                tok = Token(TokenType.COLON, ":", self.line, self.col)
                self._last_token_type = tok.type
                return tok

            if self.current_char == ",":
                self.advance()
                tok = Token(TokenType.COMMA, ",", self.line, self.col)
                self._last_token_type = tok.type
                return tok

            if self.current_char == "(":
                self._update_bracket_depth("(")
                self.advance()
                tok = Token(TokenType.LPAREN, "(", self.line, self.col)
                self._last_token_type = tok.type
                return tok
            if self.current_char == ")":
                self._update_bracket_depth(")")
                self.advance()
                tok = Token(TokenType.RPAREN, ")", self.line, self.col)
                self._last_token_type = tok.type
                return tok

            if self.current_char == "[":
                self._update_bracket_depth("[")
                self.advance()
                tok = Token(TokenType.LBRACKET, "[", self.line, self.col)
                self._last_token_type = tok.type
                return tok
            if self.current_char == "]":
                self._update_bracket_depth("]")
                self.advance()
                tok = Token(TokenType.RBRACKET, "]", self.line, self.col)
                self._last_token_type = tok.type
                return tok

            if self.current_char == "{":
                self._update_bracket_depth("{")
                self.advance()
                tok = Token(TokenType.LBRACE, "{", self.line, self.col)
                self._last_token_type = tok.type
                return tok
            if self.current_char == "}":
                self._update_bracket_depth("}")
                self.advance()
                tok = Token(TokenType.RBRACE, "}", self.line, self.col)
                self._last_token_type = tok.type
                return tok
                self.advance()
                return Token(TokenType.LBRACKET, "[")
            if self.current_char == "]":
                self.advance()
                return Token(TokenType.RBRACKET, "]")

            if self.current_char == "{":
                self.advance()
                return Token(TokenType.LBRACE, "{")
            if self.current_char == "}":
                self.advance()
                return Token(TokenType.RBRACE, "}")

            if self.current_char == "=":
                if self.peek() == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.EQ, "==")
                self.advance()
                return Token(TokenType.ASSIGN, "=")

            if self.current_char == "-":
                if self.peek() == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.MINUS_ASSIGN, "-=", self.line, self.col)
                if self.peek() == ">":
                    self.advance()
                    self.advance()
                    return Token(TokenType.ARROW, "->", self.line, self.col)
                self.advance()
                return Token(TokenType.MINUS, "-")

            if self.current_char == "+":
                if self.peek() == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.PLUS_ASSIGN, "+=", self.line, self.col)
                self.advance()
                return Token(TokenType.PLUS, "+")

            if self.current_char == "*":
                if self.peek() == "*":
                    self.advance()
                    self.advance()
                    return Token(TokenType.POWER, "**", self.line, self.col)

                if self.peek() == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.MUL_ASSIGN, "*=", self.line, self.col)

                self.advance()
                return Token(TokenType.MUL, "*", self.line, self.col)


            if self.current_char == "/":
                nxt = self.peek()

                if nxt == "/":
                    if self.pos + 2 < len(self.text) and self.text[self.pos+2] == "=":
                        self.advance()
                        self.advance()
                        self.advance()
                        return Token(TokenType.FLOORDIV_ASSIGN, "//=", self.line, self.col)

                    self.advance()
                    self.advance()
                    return Token(TokenType.FLOORDIV, "//", self.line, self.col)

                if nxt == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.DIV_ASSIGN, "/=", self.line, self.col)

                self.advance()
                return Token(TokenType.DIV, "/", self.line, self.col)

            if self.current_char == "%":
                if self.peek() == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.MOD_ASSIGN, "%=", self.line, self.col)
                self.advance()
                return Token(TokenType.MOD, "%")

            if self.current_char == "<":
                if self.peek() == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.LE, "<=")
                self.advance()
                return Token(TokenType.LT, "<")

            if self.current_char == ">":
                if self.peek() == "=":
                    self.advance()
                    self.advance()
                    return Token(TokenType.GE, ">=")
                self.advance()
                return Token(TokenType.GT, ">")

            if self.current_char == "!" and self.peek() == "=":
                self.advance()
                self.advance()
                return Token(TokenType.NEQ, "!=")

            if self.current_char == "^":
                self.advance()
                return Token(TokenType.CARET, "^")

            if self.current_char == "|":
                self.advance()
                return Token(TokenType.PIPE, "|")

            raise SyntaxError(
                f"Unrecognized token: {self.current_char} at line {self.line}, col {self.col}"
            )

        return Token(TokenType.EOF, None)

def lex(code: str):

    lx = Lexer(code)
    tokens = []
    while True:
        tok = lx.next_token()
        tokens.append(tok)
        if tok.type == TokenType.EOF:
            break
    return tokens
def lex_lines(code: str):
    tokens = lex(code)
    lines = []
    current = []
    current_line_no = 1

    for tok in tokens:
        if tok.type == TokenType.NEWLINE:
            lines.append((current, tok.line))
            current = []
        elif tok.type == TokenType.EOF:
            if current:
                # Use first token's line as fallback
                lines.append((current, current[0].line))
            break
        else:
            current.append(tok)

    # Backward-compatible: return just token lists if caller expects old format
    return lines
