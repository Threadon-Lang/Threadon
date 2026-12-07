#include <Python.h>
#include <string>
#include <vector>
#include <map>
#include <stdexcept>
#include <cstdlib>
#include <cstring>
#include <cstdio>
#include <cstdarg>

// Forward declarations
extern "C" char* threadon_py_inject_vars(const char* vars_json);
static char* __threadon_py_eval_with_vars(const char* expr, const char* vars_json);

// ============================================================================
// Threadon value representation for Python interop
// ============================================================================

struct ThValue {
    enum Kind {
        K_Float64,
        K_Int64,
        K_Bool,
        K_String,
        K_List,
        K_Dict,
        K_Struct,
        K_Class,
        K_None
    } kind;

    double f64;
    long long i64;
    bool b;
    std::string s;
    std::vector<ThValue> list;
    std::map<std::string, ThValue> dict;

    PyObject* pyobj = nullptr;

    ThValue() : kind(K_None), f64(0.0), i64(0), b(false), pyobj(nullptr) {}
};

struct ThStructView {
    PyObject* pyobj;

    ThStructView(PyObject* obj) : pyobj(obj) {
        if (!PyDict_Check(obj))
            throw std::runtime_error("Expected Python dict for struct view");
    }

    bool has_field(const std::string& name) const {
        return PyDict_GetItemString(pyobj, name.c_str()) != nullptr;
    }

    ThValue get_field(const std::string& name) const;
};

struct ThClassInstance {
    PyObject* pyobj;

    ThClassInstance(PyObject* obj) : pyobj(obj) {
    }

    bool has_attr(const std::string& name) const {
        return PyObject_HasAttrString(pyobj, name.c_str());
    }

    ThValue get_attr(const std::string& name) const;
    ThValue call_method(const std::string& name,
                        const std::vector<ThValue>& args) const;
};

static ThValue py_to_th(PyObject* obj);

static ThValue py_to_float64(PyObject* obj) {
    ThValue v;
    v.kind = ThValue::K_Float64;
    v.f64 = PyFloat_AsDouble(obj);
    return v;
}

static ThValue py_to_int64(PyObject* obj) {
    ThValue v;
    v.kind = ThValue::K_Int64;
    v.i64 = PyLong_AsLongLong(obj);
    return v;
}

static ThValue py_to_bool(PyObject* obj) {
    ThValue v;
    v.kind = ThValue::K_Bool;
    v.b = PyObject_IsTrue(obj);
    return v;
}

static ThValue py_to_string(PyObject* obj) {
    ThValue v;
    v.kind = ThValue::K_String;
    v.s = PyUnicode_AsUTF8(obj);
    return v;
}

static ThValue py_to_list(PyObject* obj) {
    ThValue v;
    v.kind = ThValue::K_List;

    Py_ssize_t n = PySequence_Size(obj);
    v.list.reserve(n);

    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject* item = PySequence_GetItem(obj, i);
        v.list.push_back(py_to_th(item));
        Py_DECREF(item);
    }

    return v;
}

static ThValue py_to_dict(PyObject* obj) {
    ThValue v;
    v.kind = ThValue::K_Dict;

    PyObject *key, *value;
    Py_ssize_t pos = 0;

    while (PyDict_Next(obj, &pos, &key, &value)) {
        std::string k = PyUnicode_AsUTF8(key);
        v.dict[k] = py_to_th(value);
    }

    return v;
}

static ThValue py_to_struct(PyObject* obj) {
    if (!PyDict_Check(obj))
        throw std::runtime_error("Expected dict for struct");

    ThValue v;
    v.kind = ThValue::K_Struct;
    v.pyobj = obj; 
    Py_INCREF(obj);
    return v;
}

static ThValue py_to_class(PyObject* obj) {
    ThValue v;
    v.kind = ThValue::K_Class;
    v.pyobj = obj;
    Py_INCREF(obj);
    return v;
}

static ThValue py_to_th(PyObject* obj) {
    if (obj == Py_None) {
        ThValue v;
        v.kind = ThValue::K_None;
        return v;
    }

    if (PyFloat_Check(obj)) return py_to_float64(obj);
    if (PyLong_Check(obj))  return py_to_int64(obj);
    if (PyBool_Check(obj))  return py_to_bool(obj);
    if (PyUnicode_Check(obj)) return py_to_string(obj);
    if (PyList_Check(obj) || PyTuple_Check(obj)) return py_to_list(obj);
    if (PyDict_Check(obj)) return py_to_dict(obj);

    return py_to_class(obj);
}

static PyObject* th_to_py(const ThValue& v);

static PyObject* th_to_py_float64(const ThValue& v) {
    return PyFloat_FromDouble(v.f64);
}

static PyObject* th_to_py_int64(const ThValue& v) {
    return PyLong_FromLongLong(v.i64);
}

static PyObject* th_to_py_bool(const ThValue& v) {
    return PyBool_FromLong(v.b ? 1 : 0);
}

static PyObject* th_to_py_string(const ThValue& v) {
    return PyUnicode_FromString(v.s.c_str());
}

static PyObject* th_to_py_list(const ThValue& v) {
    PyObject* list = PyList_New(v.list.size());
    for (size_t i = 0; i < v.list.size(); i++) {
        PyList_SetItem(list, i, th_to_py(v.list[i]));
    }
    return list;
}

static PyObject* th_to_py_dict(const ThValue& v) {
    PyObject* dict = PyDict_New();
    for (auto& [k, val] : v.dict) {
        PyDict_SetItemString(dict, k.c_str(), th_to_py(val));
    }
    return dict;
}

static PyObject* th_to_py_struct(const ThValue& v) {
    Py_INCREF(v.pyobj);
    return v.pyobj;
}

static PyObject* th_to_py_class(const ThValue& v) {
    Py_INCREF(v.pyobj);
    return v.pyobj;
}

static PyObject* th_to_py(const ThValue& v) {
    switch (v.kind) {
        case ThValue::K_Float64: return th_to_py_float64(v);
        case ThValue::K_Int64:   return th_to_py_int64(v);
        case ThValue::K_Bool:    return th_to_py_bool(v);
        case ThValue::K_String:  return th_to_py_string(v);
        case ThValue::K_List:    return th_to_py_list(v);
        case ThValue::K_Dict:    return th_to_py_dict(v);
        case ThValue::K_Struct:  return th_to_py_struct(v);
        case ThValue::K_Class:   return th_to_py_class(v);
        case ThValue::K_None:    Py_RETURN_NONE;
    }
    Py_RETURN_NONE;
}

ThValue ThStructView::get_field(const std::string& name) const {
    PyObject* val = PyDict_GetItemString(pyobj, name.c_str()); // borrowed
    if (!val)
        throw std::runtime_error("Struct field not found: " + name);
    return py_to_th(val);
}

ThValue ThClassInstance::get_attr(const std::string& name) const {
    PyObject* val = PyObject_GetAttrString(pyobj, name.c_str()); // new ref
    if (!val)
        throw std::runtime_error("Class attribute not found: " + name);
    ThValue out = py_to_th(val);
    Py_DECREF(val);
    return out;
}

ThValue ThClassInstance::call_method(const std::string& name,
                                     const std::vector<ThValue>& args) const {
    PyObject* f = PyObject_GetAttrString(pyobj, name.c_str()); // new ref
    if (!f || !PyCallable_Check(f)) {
        Py_XDECREF(f);
        throw std::runtime_error("Method not callable: " + name);
    }

    PyObject* tuple = PyTuple_New(args.size());
    for (size_t i = 0; i < args.size(); i++) {
        PyTuple_SetItem(tuple, i, th_to_py(args[i]));
    }

    PyObject* r = PyObject_CallObject(f, tuple);
    Py_DECREF(f);
    Py_DECREF(tuple);

    if (!r)
        throw std::runtime_error("Python method call failed");

    ThValue out = py_to_th(r);
    Py_DECREF(r);
    return out;
}

struct ThMethodDesc {
    std::string name;
    ThValue (*impl)(const std::vector<ThValue>& args);
};

struct ThClassDesc {
    std::string name;
    std::vector<std::string> field_names;
    std::vector<ThMethodDesc> methods;
};

static PyTypeObject* create_python_class(const ThClassDesc& desc) {
    PyTypeObject* type = (PyTypeObject*)PyType_Type.tp_alloc(&PyType_Type, 0);
    if (!type)
        throw std::runtime_error("Failed to allocate PyTypeObject");

    type->tp_name = desc.name.c_str();
    type->tp_basicsize = sizeof(PyObject);
    type->tp_flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_BASETYPE;
    type->tp_new = PyType_GenericNew;

    if (PyType_Ready(type) < 0)
        throw std::runtime_error("PyType_Ready failed");

    return type;
}

static ThClassInstance make_python_class_instance(const ThClassDesc& desc,
                                                  const std::map<std::string, ThValue>& field_values) {
    PyTypeObject* type = create_python_class(desc);
    PyObject* obj = type->tp_new(type, nullptr, nullptr);
    if (!obj)
        throw std::runtime_error("Failed to create Python class instance");

    for (auto& [name, val] : field_values) {
        PyObject* pyv = th_to_py(val);
        if (PyObject_SetAttrString(obj, name.c_str(), pyv) < 0) {
            Py_DECREF(pyv);
            Py_DECREF(obj);
            throw std::runtime_error("Failed to set attribute: " + name);
        }
        Py_DECREF(pyv);
    }

    return ThClassInstance(obj);
}

extern "C" ThStructView threadon_make_struct_from_py(PyObject* dict) {
    if (!PyDict_Check(dict))
        throw std::runtime_error("threadon_make_struct_from_py: expected dict");
    return ThStructView(dict);
}

extern "C" ThClassInstance threadon_make_class_from_py(PyObject* obj) {
    return ThClassInstance(obj);
}

extern "C" PyObject* threadon_make_pyclass_from_desc(const char* name,
                                                     ThValue* fields,
                                                     const char** field_names,
                                                     int field_count) {
    ThClassDesc desc;
    desc.name = name;
    for (int i = 0; i < field_count; i++) {
        desc.field_names.push_back(field_names[i]);
    }

    std::map<std::string, ThValue> fv;
    for (int i = 0; i < field_count; i++) {
        fv[field_names[i]] = fields[i];
    }

    ThClassInstance inst = make_python_class_instance(desc, fv);
    Py_INCREF(inst.pyobj);
    return inst.pyobj;
}

extern "C" void threadon_python_bridge_init() {
    if (!Py_IsInitialized())
        Py_Initialize();
}

// ============================================================================
// Handle conversion utilities
// ============================================================================

static PyObject* __th_handle_to_pyobj(const char* handle) {
    if (!handle) { Py_INCREF(Py_None); return Py_None; }
    if (strcmp(handle, "__threadon_null__") == 0) { Py_INCREF(Py_None); return Py_None; }
    if (strncmp(handle, "pyobj:", 6) == 0) {
        void* p = nullptr;
        if (sscanf(handle + 6, "%p", &p) == 1 && p) {
            PyObject* obj = (PyObject*)p;
            Py_INCREF(obj);
            return obj;
        }
    }
    // Fallback: treat as string
    return PyUnicode_FromString(handle);
}

static char* __th_pyobj_to_handle(PyObject* obj) {
    if (!obj) {
        return strdup("");
    }
    // For simple scalar types return a readable string representation.
    if (PyUnicode_Check(obj)) {
        const char* s = PyUnicode_AsUTF8(obj);
        return strdup(s ? s : "");
    }
    if (PyBool_Check(obj)) {
        return strdup(PyObject_IsTrue(obj) ? "true" : "false");
    }
    if (PyLong_Check(obj)) {
        PyObject* s = PyObject_Str(obj);
        const char* c = s ? PyUnicode_AsUTF8(s) : "0";
        char* out = strdup(c ? c : "0");
        Py_XDECREF(s);
        return out;
    }
    if (PyFloat_Check(obj)) {
        PyObject* s = PyObject_Str(obj);
        const char* c = s ? PyUnicode_AsUTF8(s) : "0.0";
        char* out = strdup(c ? c : "0.0");
        Py_XDECREF(s);
        return out;
    }
    if (obj == Py_None) {
        return strdup("None");
    }
    // For bytes, decode/repr
    if (PyBytes_Check(obj)) {
        PyObject* s = PyObject_Str(obj);
        const char* c = s ? PyUnicode_AsUTF8(s) : "";
        char* out = strdup(c ? c : "");
        Py_XDECREF(s);
        return out;
    }
    // Complex objects: keep as handle so methods can be called.
    Py_INCREF(obj);
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

static void __threadon_py_flush_stdio(void) {
    PyObject *ptype=NULL,*pvalue=NULL,*ptb=NULL;
    int had = PyErr_Occurred() ? 1 : 0;
    if (had) PyErr_Fetch(&ptype,&pvalue,&ptb);
    PyObject *so = PySys_GetObject((char*)"stdout");
    if (so) { PyObject *fr = PyObject_CallMethod(so, (char*)"flush", NULL); Py_XDECREF(fr); if (PyErr_Occurred()) PyErr_Clear(); }
    PyObject *se = PySys_GetObject((char*)"stderr");
    if (se) { PyObject *fr = PyObject_CallMethod(se, (char*)"flush", NULL); Py_XDECREF(fr); if (PyErr_Occurred()) PyErr_Clear(); }
    if (had) PyErr_Restore(ptype,pvalue,ptb);
}

static void __threadon_py_report_error(void) {
    if (!PyErr_Occurred()) { __threadon_py_flush_stdio(); return; }
    __threadon_py_flush_stdio();
    PyErr_Print();
}

extern "C" char* __threadon_py_method_call(char* handle, char* method, long long argc,
                                           char* a0, char* a1, char* a2, char* a3) {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = __th_handle_to_pyobj(handle);
    if (!obj) { PyErr_Clear(); return strdup(""); }

    // Special: __str__ / __repr__ / __type__ helpers
    if (method && (strcmp(method, "__threadon_str__") == 0 || strcmp(method, "to_string") == 0)) {
        PyObject* s = PyObject_Str(obj);
        const char* c = s ? PyUnicode_AsUTF8(s) : "";
        char* out = strdup(c ? c : "");
        Py_XDECREF(s);
        Py_DECREF(obj);
        return out;
    }

    PyObject* attr = PyObject_GetAttrString(obj, method ? method : "");
    Py_DECREF(obj);
    if (!attr) {
        PyErr_Clear();
        return strdup("");
    }

    PyObject* result = nullptr;
    if (PyCallable_Check(attr)) {
        char* argv[4] = {a0, a1, a2, a3};
        int n = (int)argc;
        if (n < 0) n = 0;
        if (n > 4) n = 4;
        PyObject* tuple = PyTuple_New(n);
        for (int i = 0; i < n; i++) {
            PyObject* arg = __th_handle_to_pyobj(argv[i]);
            PyTuple_SetItem(tuple, i, arg); // steals ref
        }
        result = PyObject_CallObject(attr, tuple);
        Py_DECREF(tuple);
        if (!result) {
            PyErr_Print();
            PyErr_Clear();
            Py_DECREF(attr);
            return strdup("");
        }
    } else {
        // property/attribute access: return the attribute value
        result = attr;
        Py_INCREF(result);
    }
    Py_DECREF(attr);

    char* out = __th_pyobj_to_handle(result);
    Py_DECREF(result);
    return out;
}

// ============================================================================
// Python expression evaluation
// ============================================================================

static char* __threadon_py_eval(const char* expr) {
    if (!Py_IsInitialized()) Py_Initialize();
    // Use eval for expressions, exec for statements (we use eval with mode="eval")
    PyObject* globals = PyDict_New();
    PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins());
    PyObject* result = PyRun_String(expr, Py_eval_input, globals, globals);
    Py_DECREF(globals);
    if (!result) {
        PyErr_Print();
        PyErr_Clear();
        return strdup("");
    }
    char* out = __th_pyobj_to_handle(result);
    Py_DECREF(result);
    return out;
}

extern "C" char* python_eval_python(const char* expr) {
    return __threadon_py_eval(expr);
}

extern "C" char* python_eval_python_dict(const char* expr) {
    return __threadon_py_eval(expr);
}

extern "C" char* python_eval_python_list(const char* expr) {
    return __threadon_py_eval(expr);
}

extern "C" char* python_eval_python_int(const char* expr) {
    return __threadon_py_eval(expr);
}

extern "C" char* python_eval_python_float(const char* expr) {
    return __threadon_py_eval(expr);
}

extern "C" char* python_eval_python_bool(const char* expr) {
    return __threadon_py_eval(expr);
}

extern "C" char* python_eval_python_string(const char* expr) {
    return __threadon_py_eval(expr);
}

extern "C" char* python_eval_python_string_with_handles(const char* expr, long long count, ...) {
    if (!Py_IsInitialized()) Py_Initialize();
    
    va_list args;
    va_start(args, count);
    
    // Collect variable names and handles
    const char** var_names = (const char**)malloc(sizeof(const char*) * count);
    const char** handles = (const char**)malloc(sizeof(const char*) * count);
    
    for (long long i = 0; i < count; i++) {
        var_names[i] = va_arg(args, const char*);
        handles[i] = va_arg(args, const char*);
    }
    va_end(args);
    
    PyObject* globals = PyDict_New();
    PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins());
    
    // Inject variables into globals
    for (long long i = 0; i < count; i++) {
        const char* var_name = var_names[i];
        const char* handle = handles[i];
        PyObject* obj = __th_handle_to_pyobj(handle);
        if (obj) {
            PyDict_SetItemString(globals, var_name, obj);
            Py_DECREF(obj);
        }
    }
    
    free(var_names);
    free(handles);
    
    PyObject* result = PyRun_String(expr, Py_eval_input, globals, globals);
    Py_DECREF(globals);
    if (!result) {
        PyErr_Print();
        PyErr_Clear();
        return strdup("");
    }
    
    // For python_eval_python_string_with_handles, we expect a string result
    // Return a PyString handle (which is a special PyClass handle for strings)
    if (PyUnicode_Check(result)) {
        // Result is a Python string - return as PyString handle
        char* out = __th_pyobj_to_handle(result);
        Py_DECREF(result);
        return out;
    } else {
        // Non-string result - still return as handle but log warning
        PyErr_Format(PyExc_TypeError, "python_eval_python_string_with_handles expected string result, got %s", Py_TYPE(result)->tp_name);
        PyErr_Print();
        PyErr_Clear();
        char* out = __th_pyobj_to_handle(result);
        Py_DECREF(result);
        return out;
    }
}

// ============================================================================
// Boxing helpers for scalar types
// ============================================================================

extern "C" char* __threadon_box_int(long long val) {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = PyLong_FromLongLong(val);
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

extern "C" char* __threadon_box_float(double val) {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = PyFloat_FromDouble(val);
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

extern "C" char* __threadon_box_bool(int val) {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = PyBool_FromLong(val ? 1 : 0);
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

extern "C" char* __threadon_box_pystring(const char* val) {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = PyUnicode_FromString(val ? val : "");
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

extern "C" char* __threadon_box_string(const char* val) {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = PyUnicode_FromString(val ? val : "");
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

// ============================================================================
// Boxing helpers for empty containers
// ============================================================================

extern "C" char* __threadon_box_empty_list() {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = PyList_New(0);
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

extern "C" char* __threadon_box_empty_dict() {
    if (!Py_IsInitialized()) Py_Initialize();
    PyObject* obj = PyDict_New();
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

// ============================================================================
// Boxing helpers for Threadon compound types (List, Dict) to Python objects
// ============================================================================

// Threadon List struct: { long long len; void* data; }
struct ThList { long long len; void* data; };

// Threadon Dict struct: { long long len; void* keys; void* values; }
struct ThDict { long long len; void* keys; void* values; };

// Helper to convert a Threadon scalar value to a Python object
// handle is a "pyobj:..." string or a native value string
static PyObject* th_scalar_to_pyobj(const char* handle, const char* type_name) {
    if (!handle || !*handle) {
        Py_RETURN_NONE;
    }
    
    // Check if it's already a pyobj handle
    if (strncmp(handle, "pyobj:", 6) == 0) {
        void* p = nullptr;
        if (sscanf(handle + 6, "%p", &p) == 1 && p) {
            PyObject* obj = (PyObject*)p;
            Py_INCREF(obj);
            return obj;
        }
    }
    
    // Otherwise convert based on type
    if (strcmp(type_name, "Int8") == 0 || strcmp(type_name, "Int16") == 0 || 
        strcmp(type_name, "Int32") == 0 || strcmp(type_name, "Int64") == 0 ||
        strcmp(type_name, "UInt8") == 0 || strcmp(type_name, "UInt16") == 0 ||
        strcmp(type_name, "UInt32") == 0 || strcmp(type_name, "UInt64") == 0) {
        long long val = atoll(handle);
        return PyLong_FromLongLong(val);
    }
    if (strcmp(type_name, "Float32") == 0 || strcmp(type_name, "Float64") == 0) {
        double val = atof(handle);
        return PyFloat_FromDouble(val);
    }
    if (strcmp(type_name, "Bool") == 0) {
        int val = (strcmp(handle, "true") == 0 || strcmp(handle, "True") == 0 || strcmp(handle, "1") == 0);
        return PyBool_FromLong(val);
    }
    if (strcmp(type_name, "String") == 0) {
        return PyUnicode_FromString(handle);
    }
    
    // Default: treat as string
    return PyUnicode_FromString(handle);
}

// New boxing function for List: takes element type, count, and up to 20 handles
// Signature: __threadon_box_list_from_handles(elem_type, count, handle0, handle1, ..., handle19)
extern "C" char* __threadon_box_list_from_handles(const char* elem_type, long long count, ...) {
    if (!Py_IsInitialized()) Py_Initialize();
    
    va_list args;
    va_start(args, count);
    
    PyObject* obj = PyList_New(count);
    for (long long i = 0; i < count; i++) {
        const char* handle = va_arg(args, const char*);
        PyObject* elem = th_scalar_to_pyobj(handle, elem_type);
        PyList_SetItem(obj, i, elem);
    }
    
    va_end(args);
    
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

// New boxing function for Dict: takes key_type, val_type, count, and up to 20 key/value handle pairs
// Signature: __threadon_box_dict_from_handles(key_type, val_type, count, key0, val0, key1, val1, ...)
extern "C" char* __threadon_box_dict_from_handles(const char* key_type, const char* val_type, long long count, ...) {
    if (!Py_IsInitialized()) Py_Initialize();
    
    // Collect all handles first since va_list can only be traversed once
    const char** handles = (const char**)malloc(sizeof(const char*) * count * 2);
    va_list args;
    va_start(args, count);
    for (long long i = 0; i < count * 2; i++) {
        handles[i] = va_arg(args, const char*);
    }
    va_end(args);
    
    if (!Py_IsInitialized()) Py_Initialize();
    
    PyObject* obj = PyDict_New();
    for (long long i = 0; i < count; i++) {
        const char* key_handle = handles[i * 2];
        const char* val_handle = handles[i * 2 + 1];
        PyObject* key = th_scalar_to_pyobj(key_handle, key_type);
        PyObject* val = th_scalar_to_pyobj(val_handle, val_type);
        if (!key || !val) {
            // Handle error silently
        }
        PyDict_SetItem(obj, key, val);
        Py_DECREF(key);
        Py_DECREF(val);
    }
    
    free(handles);
    
    char buf[64];
    snprintf(buf, sizeof(buf), "pyobj:%p", (void*)obj);
    return strdup(buf);
}

// ============================================================================
// Variable injection for Python expressions
// ============================================================================

// Inject a set of Threadon variables into Python globals for eval
// vars_json format: {"var_name": "pyobj_handle", ...}
// Returns empty string on success, error message on failure
extern "C" char* threadon_py_inject_vars(const char* vars_json) {
    if (!Py_IsInitialized()) Py_Initialize();
    
    PyObject* json_module = PyImport_ImportModule("json");
    if (!json_module) {
        PyErr_Clear();
        return strdup("Failed to import json module");
    }
    
    PyObject* loads = PyObject_GetAttrString(json_module, "loads");
    if (!loads) {
        Py_DECREF(json_module);
        return strdup("Failed to get json.loads");
    }
    
    PyObject* vars_str = PyUnicode_FromString(vars_json);
    PyObject* vars_dict = PyObject_CallFunctionObjArgs(loads, vars_str, NULL);
    Py_DECREF(vars_str);
    Py_DECREF(loads);
    Py_DECREF(json_module);
    
    if (!vars_dict || !PyDict_Check(vars_dict)) {
        Py_XDECREF(vars_dict);
        return strdup("Invalid JSON");
    }
    
    PyObject* globals = PyEval_GetGlobals();
    PyObject *key, *value;
    Py_ssize_t pos = 0;
    
    while (PyDict_Next(vars_dict, &pos, &key, &value)) {
        const char* var_name = PyUnicode_AsUTF8(key);
        const char* handle = PyUnicode_AsUTF8(value);
        PyObject* obj = __th_handle_to_pyobj(handle);
        if (!obj || !PyDict_SetItemString(globals, var_name, obj)) {
            Py_XDECREF(obj);
        }
    }
    
    Py_DECREF(vars_dict);
    return strdup("");
}

// ============================================================================
// Python expression evaluation with variable injection
// ============================================================================

// Evaluate a Python expression with variable injection.
// Format: expr is a single expression string.
// vars_json is a JSON string mapping variable names to their pyobj handles.
// Example: vars_json = "{\"df\": \"pyobj:0x7f...\", \"x\": \"pyobj:0x7f...\"}"
static char* __threadon_py_eval_with_vars(const char* expr, const char* vars_json) {
    if (!Py_IsInitialized()) Py_Initialize();
    
    PyObject* globals = PyDict_New();
    PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins());
    
    // Parse vars_json and inject variables into globals
    if (vars_json && vars_json[0]) {
        // Simple JSON parser for {"var": "pyobj:handle", ...}
        // For simplicity, we use Python's json module
        PyObject* json_module = PyImport_ImportModule("json");
        if (json_module) {
            PyObject* loads = PyObject_GetAttrString(json_module, "loads");
            if (loads) {
                PyObject* vars_str = PyUnicode_FromString(vars_json);
                PyObject* vars_dict = PyObject_CallFunctionObjArgs(loads, vars_str, NULL);
                Py_DECREF(vars_str);
                Py_DECREF(loads);
                if (vars_dict && PyDict_Check(vars_dict)) {
                    PyObject *key, *value;
                    Py_ssize_t pos = 0;
                    while (PyDict_Next(vars_dict, &pos, &key, &value)) {
                        const char* var_name = PyUnicode_AsUTF8(key);
                        const char* handle = PyUnicode_AsUTF8(value);
                        PyObject* obj = __th_handle_to_pyobj(handle);
                        if (!obj || !PyDict_SetItemString(globals, var_name, obj)) {
                            // Handle error silently
                        }
                        Py_DECREF(obj);
                    }
                }
                Py_DECREF(vars_dict);
            }
            Py_DECREF(json_module);
        }
    }
    
    PyObject* result = PyRun_String(expr, Py_eval_input, globals, globals);
    Py_DECREF(globals);
    if (!result) {
        PyErr_Print();
        PyErr_Clear();
        return strdup("");
    }
    char* out = __th_pyobj_to_handle(result);
    Py_DECREF(result);
    return out;
}

extern "C" char* python_eval_python_with_vars(const char* expr, const char* vars_json) {
    return __threadon_py_eval_with_vars(expr, vars_json);
}

// ============================================================================
// Python expression evaluation with variable handles (varargs)
// ============================================================================

// Evaluate a Python expression with variable handles passed directly.
// Format: expr is a single expression string.
// count is the number of variables.
// Then follow count pairs of (var_name, handle).
extern "C" char* python_eval_python_with_handles(const char* expr, long long count, ...) {
    if (!Py_IsInitialized()) Py_Initialize();
    
    va_list args;
    va_start(args, count);
    
    // Collect variable names and handles
    const char** var_names = (const char**)malloc(sizeof(const char*) * count);
    const char** handles = (const char**)malloc(sizeof(const char*) * count);
    
    for (long long i = 0; i < count; i++) {
        var_names[i] = va_arg(args, const char*);
        handles[i] = va_arg(args, const char*);
    }
    va_end(args);
    
    PyObject* globals = PyDict_New();
    PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins());
    
    // Inject variables into globals
    for (long long i = 0; i < count; i++) {
        const char* var_name = var_names[i];
        const char* handle = handles[i];
        PyObject* obj = __th_handle_to_pyobj(handle);
        if (obj) {
            PyDict_SetItemString(globals, var_name, obj);
            Py_DECREF(obj);
        }
    }
    
    free(var_names);
    free(handles);
    
    PyObject* result = PyRun_String(expr, Py_eval_input, globals, globals);
    Py_DECREF(globals);
    if (!result) {
        PyErr_Print();
        PyErr_Clear();
        return strdup("");
    }
    char* out = __th_pyobj_to_handle(result);
    Py_DECREF(result);
    return out;
}

// ============================================================================
// Python expression execution with statement support
// ============================================================================

// Execute Python statements (not just expressions) and capture stdout
// Returns captured stdout as string
static char* __threadon_py_exec_with_output(const char* code, const char* vars_json) {
    if (!Py_IsInitialized()) Py_Initialize();
    
    // Inject variables first
    if (vars_json && vars_json[0]) {
        char* err = threadon_py_inject_vars(vars_json);
        if (err && err[0]) {
            // Error
            free(err);
            return strdup("");
        }
        free(err);
    }
    
    // Capture stdout
    PyObject* sys_module = PyImport_ImportModule("sys");
    PyObject* io_module = PyImport_ImportModule("io");
    if (!sys_module || !io_module) {
        PyErr_Clear();
        return strdup("");
    }
    
    PyObject* stdout_obj = PyObject_GetAttrString(sys_module, "stdout");
    PyObject* stringio_class = PyObject_GetAttrString(io_module, "StringIO");
    PyObject* stringio = PyObject_CallObject(stringio_class, NULL);
    
    PyObject_SetAttrString(sys_module, "stdout", stringio);
    
    PyObject* globals = PyDict_New();
    PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins());
    
    PyObject* result = PyRun_String(code, Py_file_input, globals, globals);
    Py_DECREF(globals);
    
    // Restore stdout
    PyObject_SetAttrString(sys_module, "stdout", stdout_obj);
    
    if (!result) {
        PyErr_Print();
        PyErr_Clear();
        Py_DECREF(sys_module);
        Py_DECREF(io_module);
        Py_DECREF(stdout_obj);
        Py_DECREF(stringio_class);
        Py_DECREF(stringio);
        return strdup("");
    }
    
    Py_DECREF(result);
    
    // Get captured output
    PyObject* getvalue = PyObject_GetAttrString(stringio, "getvalue");
    PyObject* output = PyObject_CallObject(getvalue, NULL);
    Py_DECREF(getvalue);
    
    const char* output_str = PyUnicode_AsUTF8(output);
    char* out = strdup(output_str ? output_str : "");
    
    Py_DECREF(output);
    Py_DECREF(stringio);
    Py_DECREF(stringio_class);
    Py_DECREF(stdout_obj);
    Py_DECREF(sys_module);
    Py_DECREF(io_module);
    
    return out;
}

extern "C" char* python_exec_python_with_output(const char* code, const char* vars_json) {
    return __threadon_py_exec_with_output(code, vars_json);
}